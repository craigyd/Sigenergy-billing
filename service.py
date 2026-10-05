"""Run the dashboard as a Windows service, so it records without anyone logging in.

Install it from an administrator command prompt:

    install-service.bat

or by hand:

    .venv\\Scripts\\python.exe service.py install
    .venv\\Scripts\\python.exe service.py start

and to remove it again:

    .venv\\Scripts\\python.exe service.py stop
    .venv\\Scripts\\python.exe service.py remove

A service has no console, so everything it would have printed goes to
data\\service.log instead, and anything that escapes goes to the Windows event
log as well - otherwise a service that fails to start tells you nothing.
"""
import logging
import os
import sys
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
# A service starts in C:\Windows\System32, so nothing relative can be trusted
# and the app's own folder has to be put on the path explicitly.
if HERE not in sys.path:
    sys.path.insert(0, HERE)
os.chdir(HERE)

import servicemanager  # noqa: E402
import win32event  # noqa: E402
import win32service  # noqa: E402
import win32serviceutil  # noqa: E402

from app import store  # noqa: E402
from server import Dashboard  # noqa: E402

LOG_PATH = os.path.join(store.DATA_DIR, "service.log")


def _logger():
    os.makedirs(store.DATA_DIR, exist_ok=True)
    logger = logging.getLogger("dashboard-service")
    if not logger.handlers:
        handler = logging.FileHandler(LOG_PATH, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s  %(message)s"))
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
    return logger


class DashboardService(win32serviceutil.ServiceFramework):
    _svc_name_ = "SigenBillDashboard"
    _svc_display_name_ = "Electricity Bill Dashboard"
    _svc_description_ = ("Reads the inverter every minute and keeps the local "
                         "billing dashboard at http://localhost:5000/ up to date.")

    def __init__(self, args):
        win32serviceutil.ServiceFramework.__init__(self, args)
        self.stop_event = win32event.CreateEvent(None, 0, 0, None)
        self.log = _logger()
        self.dashboard = None

    def SvcStop(self):
        """Windows is asking us to stop. Tell it we heard, then wind down."""
        self.ReportServiceStatus(win32service.SERVICE_STOP_PENDING)
        self.log.info("Stop requested.")
        if self.dashboard is not None:
            # Shutting the server down is what releases serve_forever, which is
            # what lets SvcDoRun finish; doing it on this thread is the point.
            threading.Thread(target=self.dashboard.stop, daemon=True).start()
        win32event.SetEvent(self.stop_event)

    def SvcDoRun(self):
        servicemanager.LogMsg(servicemanager.EVENTLOG_INFORMATION_TYPE,
                              servicemanager.PYS_SERVICE_STARTED,
                              (self._svc_name_, ""))
        self.log.info("Service starting in %s", HERE)
        try:
            self.dashboard = Dashboard(log=self.log.info)
            if not self.dashboard.start():
                # Another copy already holds the lock - most likely someone has
                # the .bat running. Stop cleanly rather than fighting over it.
                self.log.warning("Another copy is already running; stopping.")
                self.ReportServiceStatus(win32service.SERVICE_STOPPED)
                return
            self.dashboard.serve_forever()
            self.log.info("Server stopped.")
        except Exception:
            self.log.exception("Service failed")
            servicemanager.LogErrorMsg(
                "Electricity Bill Dashboard failed - see %s" % LOG_PATH)
            raise
        finally:
            if self.dashboard is not None:
                self.dashboard.stop()


if __name__ == "__main__":
    if len(sys.argv) == 1:
        # Started by the service control manager rather than from a prompt.
        servicemanager.Initialize()
        servicemanager.PrepareToHostSingle(DashboardService)
        servicemanager.StartServiceCtrlDispatcher()
    else:
        win32serviceutil.HandleCommandLine(DashboardService)
