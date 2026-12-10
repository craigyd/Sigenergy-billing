"""Daily weather at your location, from Open-Meteo (free, no key, no account).

Two kinds of day are stored: ones that have happened, which the outlook learns
from by setting them beside what the house actually did, and the coming week's
forecast, which it predicts from. Only the location from Settings is sent,
already rounded to about a kilometre.
"""
import json
import threading
import urllib.parse
import urllib.request
from datetime import datetime, timedelta

from . import billing, config, store

FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"
# daylight_duration is sunrise to sunset, in seconds.
DAILY = "shortwave_radiation_sum,temperature_2m_mean,weather_code,daylight_duration"
# The forecast service also hands back the recent past, up to this many days.
# Anything older comes from the archive instead.
PAST_DAYS = 92
FORECAST_DAYS = 8                  # today and the seven after it
REFRESH = timedelta(hours=3)
RETRY = timedelta(minutes=15)
TIMEOUT_SECONDS = 15


def fetch_json(url, params):
    with urllib.request.urlopen(url + "?" + urllib.parse.urlencode(params),
                                timeout=TIMEOUT_SECONDS) as response:
        return json.load(response)


def parse(payload, today):
    """Open-Meteo's daily block as rows; days from today on are forecasts."""
    daily = payload["daily"]
    rows = []
    for index, day in enumerate(daily["time"]):
        rows.append({
            "day": day,
            "radiation_mj": daily["shortwave_radiation_sum"][index],
            "temp_c": daily["temperature_2m_mean"][index],
            "code": daily["weather_code"][index],
            "daylight_s": (daily.get("daylight_duration") or [None] * len(daily["time"]))[index],
            "forecast": day >= today.isoformat(),
        })
    return rows


class Updater:
    """Keeps the stored weather fresh, on its own thread, every few hours."""

    def __init__(self, fetch=fetch_json):
        self.fetch = fetch
        self.last_ok = None
        self.last_attempt = None
        self.last_error = None
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread = None
        self._force = False

    def start(self):
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name="weather", daemon=True)
            self._thread.start()

    def stop(self):
        self._stop.set()
        self._wake.set()

    def poke(self):
        """Fetch now - used after Settings are saved, in case the location changed."""
        self._force = True
        self._wake.set()

    def status(self):
        return {
            "last_ok": self.last_ok.isoformat(timespec="minutes") if self.last_ok else None,
            "last_error": self.last_error,
        }

    def _due(self, now):
        if self._force:
            return True
        if self.last_error and self.last_attempt and now - self.last_attempt < RETRY:
            return False
        return self.last_ok is None or now - self.last_ok >= REFRESH

    def refresh(self, now=None):
        """Fetch if it is time to. Returns True if new weather was stored."""
        now = now or datetime.now()
        try:
            cfg = config.load()
        except config.ConfigError:
            return False
        location = cfg.get("location")
        if not location or not self._due(now):
            return False
        self._force = False
        self.last_attempt = now
        try:
            self._fetch_all(location, now)
        except Exception as exc:
            self.last_error = "Could not fetch the weather: %s" % exc
            return False
        self.last_ok, self.last_error = now, None
        return True

    def _fetch_all(self, location, now):
        where = "%.2f,%.2f" % (location["latitude"], location["longitude"])
        # Weather stored for somewhere else is not weather for here.
        stored_for = store.get_note("weather_location")
        if stored_for is None or stored_for["text"] != where:
            store.forget_weather()
        base = {"latitude": "%.2f" % location["latitude"],
                "longitude": "%.2f" % location["longitude"],
                "daily": DAILY, "timezone": "auto"}
        today = now.date()

        # Recorded days too old for the forecast service: fetch each once, from the
        # archive. A day already stored as it happened is never fetched again.
        first = store.first_sample_day()
        reach = today - timedelta(days=PAST_DAYS)
        if first is not None and first < reach:
            stored = store.weather()
            missing = [day for day in billing.days_between(first, reach - timedelta(days=1))
                       if day.isoformat() not in stored or stored[day.isoformat()]["forecast"]]
            if missing:
                payload = self.fetch(ARCHIVE_URL, dict(
                    base, start_date=missing[0].isoformat(), end_date=missing[-1].isoformat()))
                store.save_weather(parse(payload, today), now)

        payload = self.fetch(FORECAST_URL, dict(
            base, past_days=PAST_DAYS, forecast_days=FORECAST_DAYS))
        store.save_weather(parse(payload, today), now)
        store.set_note("weather_location", where, now)

    def _run(self):
        while not self._stop.is_set():
            self.refresh()
            self._wake.wait(timeout=600)
            self._wake.clear()


updater = Updater()
