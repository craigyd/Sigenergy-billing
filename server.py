"""Local dashboard: live grid bill estimate plus a daily breakdown for the cycle.

Run it with:  python server.py
Then open:    http://localhost:5000/   (or http://<this-pc>:5000/ from a phone)

Everything about your setup - inverter address, register map, tariff rates,
peak windows, billing day - lives in config.json, which you fill in from the
Settings page the first time you run it.
"""
import os
import signal
import sys

from flask import Flask, redirect, send_from_directory
from werkzeug.serving import make_server

from app import config, store
from app.api import api
from app.sampler import sampler
from app.weather import updater as weather
from app.singleinstance import AlreadyRunning, SingleInstance

HERE = os.path.dirname(os.path.abspath(__file__))
STATIC = os.path.join(HERE, "static")

flask_app = Flask(__name__, static_folder=None)
flask_app.register_blueprint(api, url_prefix="/api")


@flask_app.get("/")
def home():
    """First run with nothing set up goes straight to Settings, not a dead dashboard."""
    if not config.exists():
        return redirect("/settings")
    return send_from_directory(STATIC, "index.html")


@flask_app.get("/settings")
def settings_page():
    return send_from_directory(STATIC, "settings.html")


@flask_app.get("/static/<path:filename>")
def static_file(filename):
    return send_from_directory(STATIC, filename)


def port():
    return int(os.environ.get("PORT", "5000"))


class Dashboard:
    """The running dashboard: the lock, the sampler and the web server.

    Pulled out of main() so the Windows service can drive the same thing the
    console does, and stop it cleanly on request. A service has no console to
    press Ctrl+C in, so the server has to be something we can shut down rather
    than something that blocks forever.
    """

    def __init__(self, log=print):
        self.log = log
        self._lock = None
        self._server = None
        self._serving = False

    def start(self):
        """Take the lock, start sampling and bind the port. Returns False if
        another copy already holds the lock."""
        self._lock = SingleInstance(os.path.join(store.DATA_DIR, "dashboard.lock"))
        try:
            self._lock.acquire()
        except AlreadyRunning as exc:
            self.log("%s Open http://localhost:%d/ instead of starting a second one."
                     % (exc, port()))
            self._lock = None
            return False

        store.init()
        if config.exists():
            try:
                config.load()
                sampler.start()
                weather.start()
            except config.ConfigError as exc:
                self.log("config.json has a problem, starting in Settings-only mode: %s" % exc)
        else:
            self.log("No config.json yet - open http://localhost:%d/settings." % port())

        self._server = make_server("0.0.0.0", port(), flask_app, threaded=True)
        self.log("Dashboard listening on port %d." % port())
        return True

    def serve_forever(self):
        self._serving = True
        try:
            self._server.serve_forever()
        finally:
            self._serving = False

    def stop(self):
        """Wind everything down. Safe to call twice, and safe to call when the
        server was created but never actually served.

        shutdown() waits for the serving loop to notice and exit, so calling it
        on a server that never started serving waits for ever - which would
        hang the service on stop, and look exactly like the dashboard having
        died. Only the socket needs closing in that case.
        """
        self.log("Stopping.")
        if self._server is not None:
            if self._serving:
                self._server.shutdown()
            self._server.server_close()
            self._server = None
        sampler.stop()
        weather.stop()
        if self._lock is not None:
            self._lock.release()
            self._lock = None


def _stop_on_sigterm(signum, frame):
    # Turned into the same thing Ctrl+C raises, so one shutdown path covers both.
    raise KeyboardInterrupt


def install_signal_handlers():
    """Let `docker stop` shut the dashboard down cleanly.

    Docker asks politely with SIGTERM, waits ten seconds, then kills. Without a
    handler Python ignores the polite request - as PID 1 in a container there is
    no default action - so every stop was a kill, and the lock and the database
    were left to the operating system to tidy up.
    """
    signal.signal(signal.SIGTERM, _stop_on_sigterm)


def main():
    install_signal_handlers()
    dashboard = Dashboard()
    if not dashboard.start():
        return 1
    try:
        dashboard.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        dashboard.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
