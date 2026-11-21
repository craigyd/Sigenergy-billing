"""Background thread that reads the meter on a timer and stores each reading.

The dashboard never reads the inverter itself - it reads what this has stored.
That keeps the page responsive when the inverter is slow or unreachable, and it
is what makes a daily history possible at all.
"""
import threading
from datetime import datetime

from . import billing, config, identify, meter, store


class _Pause:
    """Context manager returned by Sampler.paused(); safe to nest."""

    def __init__(self, sampler):
        self._sampler = sampler

    def __enter__(self):
        with self._sampler._lock:
            self._sampler._pause_depth += 1
        return self._sampler

    def __exit__(self, exc_type, exc, tb):
        with self._sampler._lock:
            self._sampler._pause_depth -= 1
        return False


class Sampler:
    def __init__(self):
        self._thread = None
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._lock = threading.Lock()
        self._pause_depth = 0
        self.last_ok_at = None
        self.last_error = None
        self.last_error_at = None
        self.consecutive_failures = 0
        self.learn_error = None

    def start(self):
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name="meter-sampler",
                                            daemon=True)
            self._thread.start()

    def stop(self):
        self._stop.set()
        self._wake.set()

    def poke(self):
        """Take a reading now - used after Settings are saved."""
        self._wake.set()

    def paused(self):
        """Hold off reading the inverter for the duration of a block.

        Inverters accept only a handful of simultaneous Modbus TCP connections,
        and the register finder opens its own. Without this, a scan and the
        sampler take turns being refused: the dashboard flips to METER ERROR,
        and - worse - the scan reports that nothing moved, which is exactly the
        wrong answer from a tool whose job is to say which registers move.
        """
        return _Pause(self)

    def status(self):
        with self._lock:
            return {
                "running": bool(self._thread and self._thread.is_alive()),
                "last_ok_at": self.last_ok_at.isoformat(timespec="seconds") if self.last_ok_at else None,
                "last_error": self.last_error,
                "last_error_at": self.last_error_at.isoformat(timespec="seconds") if self.last_error_at else None,
                "consecutive_failures": self.consecutive_failures,
                "paused": self._pause_depth > 0,
                "learn_error": self.learn_error,
            }

    def sample_once(self):
        """Read and store one sample. Raises on failure; the caller decides."""
        cfg = config.load()
        now = datetime.now()
        if cfg["inverter"]["reading_mode"] == "power":
            totals = self._sample_power(cfg, now)
        else:
            totals = meter.read_totals(cfg)
            store.add_sample(now, totals["import_total"], totals["export_total"],
                             power_kw=self._live_power(cfg), extras=self._extras(cfg))
        with self._lock:
            self.last_ok_at = now
            self.last_error = None
            self.consecutive_failures = 0
        return totals

    @staticmethod
    def _live_power(cfg):
        """Grid power right now, for the status line only - or None.

        In counter mode the bill comes from the counters, so a failed power read
        must not cost the counter reading that was just taken.
        """
        if "grid_power_kw" not in cfg["inverter"]["registers"]:
            return None
        try:
            return meter.read_power(cfg)
        except Exception:
            return None

    @staticmethod
    def _extras(cfg):
        """The optional solar, house and battery counters - or none of them.

        Recorded for the outlook to learn from, never billed, so a failure here
        must not cost the reading the bill is made from.
        """
        try:
            return meter.read_extras(cfg, config.EXTRA_COUNTERS)
        except Exception:
            return {}

    def _sample_power(self, cfg, now):
        """Read grid power and add the energy since the last reading to the totals.

        Everything downstream works on running kWh totals, so this keeps its own
        and stores them in the same place. The totals start from zero rather than
        from anything the inverter reports - only the differences are ever used.
        """
        power = meter.read_power(cfg)
        previous = store.latest()
        imported = previous["import_total"] if previous else 0.0
        exported = previous["export_total"] if previous else 0.0

        if previous is not None and previous["power_kw"] is not None:
            elapsed = (now - previous["at"]).total_seconds()
            limit = cfg["sampling"]["interval_seconds"] * 6
            # Nothing is added across a long gap. In counter mode the inverter
            # remembers what happened while this was not running; here there is
            # no record of it, and assuming the last reading held for eight
            # hours would invent the lot.
            if 0 < elapsed <= limit:
                gained, sent = billing.integrate_power(
                    previous["power_kw"], power, elapsed / 3600.0)
                imported += gained
                exported += sent

        store.add_sample(now, imported, exported, power_kw=power, extras=self._extras(cfg))
        self._log_candidates(cfg, now)
        return {"import_total": round(imported, 4), "export_total": round(exported, 4),
                "power_kw": power}

    def _log_candidates(self, cfg, now):
        """Record the candidate counter block, if Settings asked us to learn it.

        A failure here must not lose the reading that has just been stored, so
        it is noted and otherwise ignored - this is a setup aid, not the meter.
        """
        learn = cfg["inverter"].get("learn_counters") or {}
        if not learn.get("enabled"):
            return
        try:
            values = meter.read_block(cfg, learn["address"], learn["count"], learn["words"])
            store.log_counters(now, values)
        except Exception as exc:
            with self._lock:
                self.learn_error = str(exc)
            return
        self._apply_if_identified(cfg, learn, now)

    def _apply_if_identified(self, cfg, learn, now):
        """Switch to the real counters the moment they can be named.

        This happens unattended, and usually overnight - which is the point.
        Asking someone to come back and press a button means the answer sits
        there unused, and the registers can only be told apart at the moment
        energy actually flows, which is rarely when anyone is watching.

        It is only ever applied when the evidence is unambiguous, and the old
        config is kept as config.json.bak by the save itself.
        """
        if not identify:
            return
        result = identify.verdict(store.power_history(), store.counter_log(),
                                  scale=learn["scale"])
        if not result.get("ready"):
            return

        shape = {"words": learn["words"], "scale": learn["scale"],
                 "signed": False, "function": "holding"}
        updated = config.to_wire(cfg)
        updated["inverter"]["reading_mode"] = "counters"
        updated["inverter"]["registers"]["grid_import_kwh"] = dict(
            shape, address=result["import_address"])
        updated["inverter"]["registers"]["grid_export_kwh"] = dict(
            shape, address=result["export_address"])
        updated["inverter"]["learn_counters"]["enabled"] = False
        try:
            config.save(updated)
        except config.ConfigError as exc:
            with self._lock:
                self.learn_error = "Found the registers but could not save them: %s" % exc
            return

        store.set_note(
            "counters_found",
            "Found your grid registers while you were away: %d counts what you draw "
            "from the grid, %d counts what you send to it. Switched to reading them "
            "directly, which is more accurate than adding up power. Worked out from "
            "%.2f kWh drawn and %.2f kWh sent."
            % (result["import_address"], result["export_address"],
               result["imported_kwh"], result["exported_kwh"]), now)

    def _run(self):
        store.init()
        while not self._stop.is_set():
            interval = 60
            try:
                interval = config.load()["sampling"]["interval_seconds"]
                with self._lock:
                    held_off = self._pause_depth > 0
                if not held_off:
                    self.sample_once()
            except Exception as exc:
                with self._lock:
                    self.last_error = str(exc)
                    self.last_error_at = datetime.now()
                    self.consecutive_failures += 1
            self._wake.wait(timeout=interval)
            self._wake.clear()


sampler = Sampler()
