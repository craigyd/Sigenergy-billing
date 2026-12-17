"""SQLite storage for meter samples.

Only the raw counter readings are stored. Days, time-of-use bands and money are
all derived at query time, so correcting a tariff rate or a peak window in
Settings re-prices the history instead of leaving old days priced at the old,
wrong number.
"""
import os
import sqlite3
from datetime import datetime, timedelta
from threading import local

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(HERE, "data")
DB_PATH = os.path.join(DATA_DIR, "samples.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS samples (
    ts           INTEGER PRIMARY KEY,
    import_total REAL NOT NULL,
    export_total REAL NOT NULL
);
"""

_thread = local()

# Columns for config.EXTRA_COUNTERS, named after them.
EXTRA_COLUMNS = ["solar_kwh", "house_kwh", "battery_in_kwh", "battery_out_kwh"]

# One row per day of weather at the configured location. `forecast` is 1 for a
# day that has not happened yet, so a forecast is never mistaken for what the
# day turned out to be.
WEATHER_SCHEMA = """
CREATE TABLE IF NOT EXISTS weather (
    day          TEXT PRIMARY KEY,
    radiation_mj REAL,
    temp_c       REAL,
    code         INTEGER,
    forecast     INTEGER NOT NULL,
    fetched_at   INTEGER NOT NULL
);
"""


NOTES_SCHEMA = """
CREATE TABLE IF NOT EXISTS notes (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    at    INTEGER NOT NULL
);
"""

COUNTER_LOG_SCHEMA = """
CREATE TABLE IF NOT EXISTS counter_log (
    ts      INTEGER NOT NULL,
    address INTEGER NOT NULL,
    value   INTEGER NOT NULL,
    PRIMARY KEY (ts, address)
);
"""


def _migrate(conn):
    """Bring an older database up to the current shape.

    power_kw arrived with the power-integration reading mode. Databases written
    before it exist in the wild - this one's, at least - so the column is added
    rather than assumed, and stays NULL for rows recorded from kWh counters.
    """
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(samples)")}
    if "power_kw" not in columns:
        conn.execute("ALTER TABLE samples ADD COLUMN power_kw REAL")
        conn.commit()
    # The optional extra counters arrived later still, and are NULL before that.
    for name in EXTRA_COLUMNS:
        if name not in columns:
            try:
                conn.execute("ALTER TABLE samples ADD COLUMN %s REAL" % name)
            except sqlite3.OperationalError as exc:
                # The web server and the sampler each open a connection at start-up;
                # whichever gets here second finds the column already added.
                if "duplicate column" not in str(exc):
                    raise
    conn.commit()
    conn.executescript(WEATHER_SCHEMA)
    # Sunrise-to-sunset arrived later; rows stored before it are left NULL.
    if "daylight_s" not in {row["name"] for row in conn.execute("PRAGMA table_info(weather)")}:
        try:
            conn.execute("ALTER TABLE weather ADD COLUMN daylight_s REAL")
        except sqlite3.OperationalError as exc:
            if "duplicate column" not in str(exc):
                raise
        conn.commit()


def _connect():
    """One connection per thread - sqlite3 objects are not shareable across them."""
    conn = getattr(_thread, "conn", None)
    if conn is None:
        os.makedirs(DATA_DIR, exist_ok=True)
        conn = sqlite3.connect(DB_PATH, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(SCHEMA)
        conn.executescript(COUNTER_LOG_SCHEMA)
        conn.executescript(NOTES_SCHEMA)
        _migrate(conn)
        conn.commit()
        _thread.conn = conn
    return conn


def init():
    _connect()


def add_sample(moment, import_total, export_total, power_kw=None, extras=None):
    """Record one reading. A second reading in the same second replaces the first.

    `power_kw` is the instantaneous grid power, where a power register is set.
    Power-integration mode needs it to integrate the next interval across a
    restart; in both modes it is what the dashboard shows as flowing right now.
    `extras` is {name: kWh} for the optional counters in EXTRA_COLUMNS.
    """
    extras = extras or {}
    values = [None if extras.get(name) is None else float(extras[name])
              for name in EXTRA_COLUMNS]
    conn = _connect()
    conn.execute(
        "INSERT INTO samples (ts, import_total, export_total, power_kw, %s) "
        "VALUES (?, ?, ?, ?, %s) "
        "ON CONFLICT(ts) DO UPDATE SET import_total=excluded.import_total, "
        "export_total=excluded.export_total, power_kw=excluded.power_kw, %s"
        % (", ".join(EXTRA_COLUMNS), ", ".join("?" * len(EXTRA_COLUMNS)),
           ", ".join("%s=excluded.%s" % (name, name) for name in EXTRA_COLUMNS)),
        [int(moment.timestamp()), float(import_total), float(export_total),
         None if power_kw is None else float(power_kw)] + values)
    conn.commit()


def latest():
    row = _connect().execute(
        "SELECT ts, import_total, export_total, power_kw, %s FROM samples "
        "ORDER BY ts DESC LIMIT 1" % ", ".join(EXTRA_COLUMNS)).fetchone()
    if row is None:
        return None
    return {
        "at": datetime.fromtimestamp(row["ts"]),
        "import_total": row["import_total"],
        "export_total": row["export_total"],
        "power_kw": row["power_kw"],
        "extras": {name: row[name] for name in EXTRA_COLUMNS},
    }


def recent_power(count):
    """The last few readings' grid power, newest first."""
    rows = _connect().execute(
        "SELECT ts, power_kw FROM samples ORDER BY ts DESC LIMIT ?", (count,)).fetchall()
    return [{"at": datetime.fromtimestamp(r["ts"]), "power_kw": r["power_kw"]} for r in rows]


def save_weather(days, fetched_at):
    """Store daily weather rows: [{day, radiation_mj, temp_c, code, daylight_s, forecast}]."""
    conn = _connect()
    conn.executemany(
        "INSERT INTO weather (day, radiation_mj, temp_c, code, daylight_s, forecast, fetched_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(day) DO UPDATE SET radiation_mj=excluded.radiation_mj, "
        "temp_c=excluded.temp_c, code=excluded.code, daylight_s=excluded.daylight_s, "
        "forecast=excluded.forecast, fetched_at=excluded.fetched_at",
        [(d["day"], d["radiation_mj"], d["temp_c"], d["code"], d.get("daylight_s"),
          int(bool(d["forecast"])), int(fetched_at.timestamp())) for d in days])
    conn.commit()


def weather():
    """Every stored day of weather, as {iso day: row}."""
    rows = _connect().execute(
        "SELECT day, radiation_mj, temp_c, code, daylight_s, forecast, fetched_at "
        "FROM weather").fetchall()
    return {row["day"]: {"radiation_mj": row["radiation_mj"], "temp_c": row["temp_c"],
                         "code": row["code"], "daylight_s": row["daylight_s"],
                         "forecast": bool(row["forecast"]),
                         "fetched_at": datetime.fromtimestamp(row["fetched_at"])}
            for row in rows}


def forget_weather():
    """Drop all stored weather - it belongs to a location that has just changed."""
    conn = _connect()
    conn.execute("DELETE FROM weather")
    conn.commit()


def samples_between(start_day, end_day):
    """Readings covering [start_day, end_day].

    Each row is (local datetime, epoch seconds, import, export). The epoch value
    rides along because local time is not a reliable clock - it jumps forward an
    hour at the start of daylight saving and back an hour at the end - and real
    elapsed time is what the energy has to be spread over.

    One sample before the window is included where it exists, so the first
    interval of the first day is not silently lost.
    """
    conn = _connect()
    start_ts = int(datetime.combine(start_day, datetime.min.time()).timestamp())
    end_ts = int((datetime.combine(end_day, datetime.min.time())
                  + timedelta(days=1)).timestamp())
    # One reading either side of the window, where they exist: without the one
    # before, the first interval of the first day has nothing to subtract from;
    # without the one after, the stretch from the last reading of the window to
    # the next one is counted in neither window. The allocator splits anything
    # that overhangs back onto the right day.
    rows = conn.execute(
        "SELECT ts, import_total, export_total FROM samples "
        "WHERE ts >= (SELECT COALESCE(MAX(ts), ?) FROM samples WHERE ts < ?) "
        "AND ts <= (SELECT COALESCE(MIN(ts), ?) FROM samples WHERE ts >= ?) "
        "ORDER BY ts",
        (start_ts, start_ts, end_ts, end_ts)).fetchall()
    return [(datetime.fromtimestamp(r["ts"]), r["ts"], r["import_total"], r["export_total"])
            for r in rows]


def extra_samples(name, start_day, end_day):
    """One optional counter's readings covering [start_day, end_day].

    The same shape as samples_between, with the counter in the import place and
    nothing exported, so billing.allocate can split it into days the same way.
    Readings taken before the counter was set up have no value and are skipped,
    as are the ones either side of the window that lack it.
    """
    if name not in EXTRA_COLUMNS:
        raise ValueError("no such counter: %s" % name)
    conn = _connect()
    start_ts = int(datetime.combine(start_day, datetime.min.time()).timestamp())
    end_ts = int((datetime.combine(end_day, datetime.min.time())
                  + timedelta(days=1)).timestamp())
    rows = conn.execute(
        "SELECT ts, {c} AS total FROM samples WHERE {c} IS NOT NULL "
        "AND ts >= (SELECT COALESCE(MAX(ts), ?) FROM samples WHERE ts < ? AND {c} IS NOT NULL) "
        "AND ts <= (SELECT COALESCE(MIN(ts), ?) FROM samples WHERE ts >= ? AND {c} IS NOT NULL) "
        "ORDER BY ts".format(c=name),
        (start_ts, start_ts, end_ts, end_ts)).fetchall()
    return [(datetime.fromtimestamp(r["ts"]), r["ts"], r["total"], 0.0) for r in rows]


def count():
    return _connect().execute("SELECT COUNT(*) AS n FROM samples").fetchone()["n"]


def first_sample_day():
    """The local date of the earliest reading, or None before there is one."""
    row = _connect().execute("SELECT MIN(ts) AS t FROM samples").fetchone()
    return None if row["t"] is None else datetime.fromtimestamp(row["t"]).date()


def samples_signature(start_day, end_day):
    """Everything samples_between(start_day, end_day) would read, in three numbers.

    The reading before the window, how many inside it, and the reading after
    it. If none of these has changed, the window's figures have not either -
    which lets a finished billing cycle be priced once instead of every poll.
    """
    start_ts = int(datetime.combine(start_day, datetime.min.time()).timestamp())
    end_ts = int((datetime.combine(end_day, datetime.min.time())
                  + timedelta(days=1)).timestamp())
    row = _connect().execute(
        "SELECT (SELECT MAX(ts) FROM samples WHERE ts < ?) AS before, "
        "(SELECT COUNT(*) FROM samples WHERE ts >= ? AND ts < ?) AS inside, "
        "(SELECT MIN(ts) FROM samples WHERE ts >= ?) AS after",
        (start_ts, start_ts, end_ts, end_ts)).fetchone()
    return (row["before"], row["inside"], row["after"])


def set_note(key, value, moment):
    """Record something the app worked out, to tell the user about later."""
    conn = _connect()
    conn.execute("INSERT INTO notes (key, value, at) VALUES (?, ?, ?) "
                 "ON CONFLICT(key) DO UPDATE SET value=excluded.value, at=excluded.at",
                 (key, str(value), int(moment.timestamp())))
    conn.commit()


def get_note(key):
    row = _connect().execute("SELECT value, at FROM notes WHERE key = ?", (key,)).fetchone()
    if row is None:
        return None
    return {"text": row["value"], "at": datetime.fromtimestamp(row["at"])}


def log_counters(moment, values):
    """Record a block of raw counter values, for working out what they are.

    Used while the app is learning which register is grid import and which is
    export: it cannot be told from the values alone, only from which one climbs
    when energy actually flows that way.
    """
    if not values:
        return
    ts = int(moment.timestamp())
    conn = _connect()
    # Keep a week at most. If the registers are never identified this would
    # otherwise grow for as long as the dashboard runs, and a week is far more
    # than enough to catch both a night of importing and a day of exporting.
    conn.execute("DELETE FROM counter_log WHERE ts < ?", (ts - 7 * 86400,))
    conn.executemany(
        "INSERT INTO counter_log (ts, address, value) VALUES (?, ?, ?) "
        "ON CONFLICT(ts, address) DO UPDATE SET value=excluded.value",
        [(ts, int(a), int(v)) for a, v in values.items()])
    conn.commit()


def counter_log(since=None):
    """Logged counter readings as {address: [(datetime, value), ...]}."""
    conn = _connect()
    if since is None:
        rows = conn.execute(
            "SELECT ts, address, value FROM counter_log ORDER BY ts").fetchall()
    else:
        rows = conn.execute(
            "SELECT ts, address, value FROM counter_log WHERE ts >= ? ORDER BY ts",
            (int(since.timestamp()),)).fetchall()
    out = {}
    for row in rows:
        out.setdefault(row["address"], []).append(
            (datetime.fromtimestamp(row["ts"]), row["value"]))
    return out


def power_history():
    """[(datetime, power_kw), ...] for every stored reading that has one."""
    rows = _connect().execute(
        "SELECT ts, power_kw FROM samples WHERE power_kw IS NOT NULL ORDER BY ts"
    ).fetchall()
    return [(datetime.fromtimestamp(r["ts"]), r["power_kw"]) for r in rows]


def counter_log_span():
    """(first, last, rows) for what has been logged, or (None, None, 0)."""
    row = _connect().execute(
        "SELECT MIN(ts) AS a, MAX(ts) AS b, COUNT(*) AS n FROM counter_log").fetchone()
    if not row or not row["n"]:
        return None, None, 0
    return (datetime.fromtimestamp(row["a"]), datetime.fromtimestamp(row["b"]), row["n"])


def clear_counter_log():
    conn = _connect()
    conn.execute("DELETE FROM counter_log")
    conn.commit()


def forget_samples(since=None):
    """Delete stored readings, after taking a backup that is checked first.

    Used when the register map turns out to have been wrong: the bad readings
    have to go, or they keep the dashboard flagged for the rest of the cycle.

    The backup is written, re-opened and counted before a single row is removed.
    A file existing, or being non-empty, is not evidence that it holds the data.
    Returns (rows_deleted, backup_path).
    """
    conn = _connect()
    if since is None:
        doomed = conn.execute("SELECT COUNT(*) AS n FROM samples").fetchone()["n"]
    else:
        doomed = conn.execute("SELECT COUNT(*) AS n FROM samples WHERE ts >= ?",
                              (int(since.timestamp()),)).fetchone()["n"]
    if doomed == 0:
        return 0, None

    total = count()
    # Never overwrite an existing backup: find a free name instead of refusing,
    # or two clears in the same second would leave the second one with nowhere
    # to put the data - and clearing would fail outright.
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_path = os.path.join(DATA_DIR, "samples-%s.backup.db" % stamp)
    suffix = 1
    while os.path.exists(backup_path):
        backup_path = os.path.join(DATA_DIR, "samples-%s-%d.backup.db" % (stamp, suffix))
        suffix += 1
        if suffix > 1000:
            raise RuntimeError("Could not find a free backup filename in %s." % DATA_DIR)
    conn.execute("VACUUM INTO ?", (backup_path,))

    # Verify by reading the backup back, not by looking at the file.
    check = sqlite3.connect(backup_path)
    try:
        backed_up = check.execute("SELECT COUNT(*) FROM samples").fetchone()[0]
    finally:
        check.close()
    if backed_up != total:
        raise RuntimeError(
            "Backup holds %d readings but there are %d; nothing was deleted."
            % (backed_up, total))

    if since is None:
        conn.execute("DELETE FROM samples")
    else:
        conn.execute("DELETE FROM samples WHERE ts >= ?", (int(since.timestamp()),))
    conn.commit()
    return doomed, backup_path
