"""Tests for the Dashboard lifecycle the console and the Windows service share.

A service has no console to interrupt, so it has to be able to stop the server
and let go of the lock on request. If stop() leaves the lock held, the service
restarts into "another copy is already running" and never comes back - which
looks exactly like the dashboard having died.
"""
import os
import shutil
import socket
import sys
import tempfile
import unittest
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import config, store  # noqa: E402
import server  # noqa: E402


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class DashboardLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self._old = (store.DATA_DIR, store.DB_PATH, config.CONFIG_PATH,
                     config._cached, os.environ.get("PORT"))
        store.DATA_DIR = self.folder
        store.DB_PATH = os.path.join(self.folder, "samples.db")
        # No config file: the sampler stays stopped, so nothing reaches for an
        # inverter that is not there.
        config.CONFIG_PATH = os.path.join(self.folder, "config.json")
        config._cached = None
        self._drop()
        self.port = free_port()
        os.environ["PORT"] = str(self.port)
        self.running = []

    def tearDown(self):
        # Clean up on a worker with a deadline. A stop() that never returns is
        # exactly the defect these tests exist to catch, and doing it inline
        # here would hang the whole suite instead of failing one test.
        import threading
        for dash in self.running:
            worker = threading.Thread(target=self._quiet_stop, args=(dash,), daemon=True)
            worker.start()
            worker.join(timeout=5)
        (store.DATA_DIR, store.DB_PATH, config.CONFIG_PATH,
         config._cached, old_port) = self._old
        if old_port is None:
            os.environ.pop("PORT", None)
        else:
            os.environ["PORT"] = old_port
        self._drop()
        shutil.rmtree(self.folder, ignore_errors=True)

    @staticmethod
    def _quiet_stop(dash):
        try:
            dash.stop()
        except Exception:
            pass

    def _drop(self):
        conn = getattr(store._thread, "conn", None)
        if conn is not None:
            conn.close()
            store._thread.conn = None

    def start(self):
        dash = server.Dashboard(log=lambda *a: None)
        started = dash.start()
        if started:
            self.running.append(dash)
        return dash, started

    def test_it_starts(self):
        _dash, started = self.start()
        self.assertTrue(started)

    def test_a_second_copy_is_refused(self):
        self.start()
        _dash, started = self.start()
        self.assertFalse(started, "two copies would double-count in power mode")

    def test_the_second_copy_points_at_the_port_the_first_is_on(self):
        """On a Mac the dashboard runs on 5050; sending people to 5000 opens AirPlay."""
        self.start()
        said = []
        server.Dashboard(log=said.append).start()
        self.assertEqual(len(said), 1)
        self.assertIn("http://localhost:%d/" % self.port, said[0])
        self.assertIn("already running", said[0])

    def test_stopping_releases_the_lock_so_it_can_start_again(self):
        dash, _ = self.start()
        self.stop_promptly(dash)
        self.running.remove(dash)
        _again, started = self.start()
        self.assertTrue(started, "a service that cannot restart looks like one that died")

    def test_stopping_twice_is_harmless(self):
        dash, _ = self.start()
        self.stop_promptly(dash)
        self.stop_promptly(dash)
        self.running.remove(dash)

    def test_stop_returns_promptly_when_it_never_served(self):
        """The service path: start, then stop without ever serving.

        Asserted with a watchdog rather than just calling stop(), because the
        way this breaks is by never returning - and a test that hangs reports
        far worse than a test that fails.
        """
        dash, _ = self.start()
        self.stop_promptly(dash)
        self.running.remove(dash)

    def stop_promptly(self, dash, seconds=10):
        import threading
        done = threading.Event()

        def run():
            dash.stop()
            done.set()

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        self.assertTrue(done.wait(seconds),
                        "stop() did not return within %ds - the service would "
                        "hang on stop and never come back" % seconds)

    def test_the_port_is_actually_listening(self):
        self.start()
        import threading
        # Capture anything serve_forever raises. Skipping shutdown() and just
        # closing the socket underneath it does stop the loop - by making it
        # throw - which in the service means a clean stop is logged as a crash.
        self.serve_error = None

        def serve():
            try:
                self.running[0].serve_forever()
            except Exception as exc:
                self.serve_error = exc

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        try:
            url = "http://127.0.0.1:%d/api/live" % self.port
            try:
                urllib.request.urlopen(url, timeout=5)
            except urllib.error.HTTPError as exc:
                # 409 is the right answer with no config.json - it responded.
                self.assertEqual(exc.code, 409)
        finally:
            # Serving here, so shutdown() is the right call - but still on a
            # deadline, so a regression fails this test rather than the suite.
            dash = self.running[0]
            self.running.clear()
            self.stop_promptly(dash)
            thread.join(timeout=5)
        # The serving loop must actually have ended. If stop() skips shutdown()
        # the loop runs forever, and in the service that means it never finishes
        # stopping - the usual case, not an edge case.
        self.assertFalse(thread.is_alive(),
                         "serve_forever() never returned after stop()")
        self.assertIsNone(self.serve_error,
                          "stopping should not make the server throw: %r" % self.serve_error)

    def test_the_port_is_free_again_after_stopping(self):
        dash, _ = self.start()
        self.stop_promptly(dash)
        self.running.remove(dash)
        # Deliberately no SO_REUSEADDR: with it, Windows lets this bind even
        # when the old socket is still open, so the test would pass whether or
        # not the server actually closed it.
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", self.port))     # must not raise


class ServiceModuleTests(unittest.TestCase):
    """The service wrapper has to at least be importable and well formed.

    It cannot be exercised properly without installing it, so what is checked
    here is the part that silently goes wrong: the service failing to find the
    app because a service starts in C:\\Windows\\System32, not in this folder.
    """

    def source(self):
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(here, "service.py"), encoding="utf-8") as fh:
            return fh.read()

    def test_it_puts_its_own_folder_on_the_path(self):
        body = self.source()
        self.assertIn("sys.path.insert", body)
        self.assertIn("os.chdir(HERE)", body)

    def test_it_logs_to_a_file_because_a_service_has_no_console(self):
        self.assertIn("FileHandler", self.source())

    def test_it_uses_the_shared_dashboard_rather_than_its_own_copy(self):
        self.assertIn("from server import Dashboard", self.source())

    def test_the_install_scripts_use_windows_line_endings(self):
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for name in ("install-service.bat", "uninstall-service.bat"):
            with open(os.path.join(here, name), "rb") as fh:
                body = fh.read()
            self.assertEqual(body.replace(b"\r\n", b"").count(b"\n"), 0,
                             "%s has Unix line endings; cmd needs CRLF" % name)

    def test_the_installer_refuses_to_run_without_administrator_rights(self):
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(here, "install-service.bat"), encoding="ascii") as fh:
            body = fh.read()
        self.assertIn("net session", body)
        self.assertIn("notadmin", body)


if __name__ == "__main__":
    unittest.main(verbosity=2)


class ServiceDllTests(unittest.TestCase):
    """The service needs Python's DLLs beside pythonservice.exe.

    It runs as LocalSystem, which cannot see a Python installed under a user's
    own folder. Without the DLLs beside it, the service never loads and Windows
    reports only a timeout - which is exactly how the first install failed.
    """

    def setUp(self):
        import service_dlls
        self.mod = service_dlls
        self.folder = tempfile.mkdtemp()
        self.base = os.path.join(self.folder, "Python310")
        self.venv = os.path.join(self.folder, "venv")
        os.makedirs(os.path.join(self.base, "Lib", "site-packages", "pywin32_system32"))
        os.makedirs(self.venv)
        for name in ("python310.dll", "python3.dll"):
            open(os.path.join(self.base, name), "w").close()
        for name in ("pywintypes310.dll", "pythoncom310.dll"):
            open(os.path.join(self.base, "Lib", "site-packages", "pywin32_system32", name), "w").close()

    def tearDown(self):
        shutil.rmtree(self.folder, ignore_errors=True)

    def test_a_fresh_venv_is_missing_what_the_service_needs(self):
        self.assertEqual(self.mod.missing(self.venv, "310"),
                         ["python310.dll", "pywintypes310.dll"])

    def test_copying_puts_everything_beside_the_service_program(self):
        self.mod.copy(self.base, self.venv, "310")
        self.assertEqual(self.mod.missing(self.venv, "310"), [])
        for name in ("python310.dll", "python3.dll", "pywintypes310.dll", "pythoncom310.dll"):
            self.assertTrue(os.path.exists(os.path.join(self.venv, name)), name)

    def test_running_it_twice_is_harmless(self):
        self.mod.copy(self.base, self.venv, "310")
        self.mod.copy(self.base, self.venv, "310")
        self.assertEqual(self.mod.missing(self.venv, "310"), [])

    def test_the_installer_actually_runs_the_dll_step(self):
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(here, "install-service.bat"), encoding="ascii") as fh:
            body = fh.read()
        self.assertIn("service_dlls.py", body)
        dll_step = body.index("service_dlls.py")
        start_step = body.index("service.py start")
        self.assertLess(dll_step, start_step, "DLLs must be in place before the start")

    def test_the_installer_stops_a_hand_started_copy_before_starting(self):
        """Otherwise the service finds the lock taken and stops at once."""
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(here, "install-service.bat"), encoding="ascii") as fh:
            body = fh.read()
        stop = body.index("Stop-Process")
        start = body.index("service.py start")
        self.assertLess(stop, start)

    def test_the_installer_checks_it_is_really_running(self):
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(here, "install-service.bat"), encoding="ascii") as fh:
            body = fh.read()
        self.assertIn('find "RUNNING"', body)
        self.assertIn("127.0.0.1:5000", body)


class InstallerFlowTests(unittest.TestCase):
    """The installer's control flow, read as a program rather than as text.

    A text replacement once matched twice and dropped a "could not set the
    environment ... exit" block straight after step 2, so the installer would
    have failed every time, before it ever reached the service. A file that only
    contains the right words passes a "does it mention X" test; these check the
    order things happen in and where it can stop.
    """

    def body(self):
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(here, "install-service.bat"), encoding="ascii") as fh:
            return fh.read()

    def main_flow(self):
        """Everything from the top to the success message."""
        body = self.body()
        return body[:body.index("Done, and checked")]

    def test_nothing_on_the_success_path_exits_early(self):
        self.assertNotIn("exit /b 1", self.main_flow(),
                         "the installer can stop before reaching the service")

    def test_every_label_is_defined_exactly_once(self):
        import re
        labels = re.findall(r"^:(\w+)\s*$", self.body(), re.MULTILINE)
        duplicates = sorted(set(l for l in labels if labels.count(l) > 1))
        self.assertEqual(duplicates, [], "labels defined twice: %s" % duplicates)

    def test_every_goto_has_somewhere_to_go(self):
        import re
        body = self.body()
        labels = set(re.findall(r"^:(\w+)\s*$", body, re.MULTILINE))
        targets = set(re.findall(r"goto :(\w+)", body))
        self.assertEqual(sorted(targets - labels), [])

    def test_the_six_steps_run_in_order(self):
        flow = self.main_flow()
        positions = [flow.index("[%d/6]" % n) for n in range(1, 7)]
        self.assertEqual(positions, sorted(positions))

    def test_the_environment_is_set_after_registering_and_before_starting(self):
        flow = self.main_flow()
        register = flow.index("[3/6]")
        environment = flow.index("service_dlls.py --environment")
        start = flow.index("service.py start")
        self.assertLess(register, environment)
        self.assertLess(environment, start)

    @unittest.skipUnless(os.name == "nt", "Windows batch file")
    def test_it_refuses_to_run_without_administrator_rights(self):
        """Actually run it. This shell is not elevated, so it must stop at the
        admin check - which also proves cmd can parse the whole file."""
        import subprocess
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        check = subprocess.run(["net", "session"], capture_output=True)
        if check.returncode == 0:
            self.skipTest("running elevated - this would really install the service")
        result = subprocess.run(["cmd", "/c", os.path.join(here, "install-service.bat")],
                                stdin=subprocess.DEVNULL, capture_output=True,
                                text=True, timeout=60)
        self.assertIn("has to run as administrator", result.stdout)
        self.assertNotIn("[1/6]", result.stdout, "it went past the admin check")


class ServiceEnvironmentTests(unittest.TestCase):
    def test_it_builds_windows_paths_even_when_run_on_linux(self):
        """These go into a Windows registry value. On 3 October this test's
        sibling failed the Docker build, because os.path on Linux joined them
        with "/" and produced "C:\\app/.venv/..."."""
        import posixpath
        import service_dlls
        real = service_dlls.os.path
        service_dlls.os.path = posixpath          # behave as if on Linux
        try:
            entries = service_dlls.service_environment(r"C:\app", r"C:\Python310")
        finally:
            service_dlls.os.path = real
        self.assertNotIn("/", entries[1])

    def test_it_points_python_at_the_venv_packages_and_pywin32(self):
        import service_dlls
        entries = service_dlls.service_environment(r"C:\app", r"C:\Python310")
        self.assertEqual(entries[0], r"PYTHONHOME=C:\Python310")
        path = entries[1].split("=", 1)[1].split(";")
        self.assertIn(r"C:\app", path)
        self.assertIn(r"C:\app\.venv\Lib\site-packages", path)
        self.assertIn(r"C:\app\.venv\Lib\site-packages\win32", path,
                      "servicemanager lives here - without it the service cannot start")
        self.assertIn(r"C:\app\.venv\Lib\site-packages\win32\lib", path)
