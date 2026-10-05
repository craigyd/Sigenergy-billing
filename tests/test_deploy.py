"""Tests for the pieces that move the dashboard to the Linux box.

The deploy runs on a machine these tests cannot reach, so what is checked here
is everything that can be checked from Windows: the database snapshot that
carries the history across, the files that have to be right for Linux, and the
container settings that would silently produce wrong bills if they were wrong.
"""
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(HERE, "deploy"))

import snapshot  # noqa: E402


def read(name):
    with open(os.path.join(HERE, name), "rb") as fh:
        return fh.read()


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.live = os.path.join(self.folder, "samples.db")
        self.target = os.path.join(self.folder, "snapshot.db")

    def tearDown(self):
        shutil.rmtree(self.folder, ignore_errors=True)

    def make_live(self, rows, wal=False):
        conn = sqlite3.connect(self.live)
        if wal:
            conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE samples (ts INTEGER PRIMARY KEY, import_total REAL, export_total REAL)")
        conn.executemany("INSERT INTO samples VALUES (?, ?, ?)",
                         [(i, float(i), float(i)) for i in range(rows)])
        conn.commit()
        return conn

    def test_every_reading_is_carried_across(self):
        self.make_live(500).close()
        self.assertEqual(snapshot.snapshot(self.live, self.target), (500, 500))

    def test_readings_still_in_the_write_ahead_log_are_included(self):
        """The real situation: the app's own connection is still open.

        Recent readings sit in samples.db-wal until a checkpoint. Copying
        samples.db on its own would leave them behind.
        """
        conn = self.make_live(10, wal=True)
        conn.execute("PRAGMA wal_autocheckpoint=0")
        conn.executemany("INSERT INTO samples VALUES (?, ?, ?)",
                         [(1000 + i, 1.0, 1.0) for i in range(50)])
        conn.commit()
        self.assertTrue(os.path.exists(self.live + "-wal"))
        try:
            self.assertEqual(snapshot.snapshot(self.live, self.target), (60, 60))
        finally:
            conn.close()

    def test_it_refuses_to_overwrite_an_existing_file(self):
        self.make_live(5).close()
        with open(self.target, "w") as fh:
            fh.write("something important")
        with self.assertRaises(SystemExit):
            snapshot.snapshot(self.live, self.target)
        with open(self.target) as fh:
            self.assertEqual(fh.read(), "something important")

    def test_a_missing_database_fails_without_creating_one(self):
        """A plain sqlite3.connect() would create an empty database here."""
        with self.assertRaises(SystemExit):
            snapshot.snapshot(self.live, self.target)
        self.assertFalse(os.path.exists(self.live),
                         "a blank samples.db was left where the real one should be")

    def test_the_command_line_reports_and_exits_cleanly(self):
        self.make_live(7).close()
        result = subprocess.run([sys.executable, os.path.join(HERE, "deploy", "snapshot.py"),
                                 self.live, self.target], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.split(), ["7", "7"])


class LinuxFileTests(unittest.TestCase):
    """Files that run on Linux must not carry Windows line endings."""

    def test_remote_script_has_unix_line_endings(self):
        self.assertNotIn(b"\r", read("deploy/remote.sh"),
                         "bash fails on a Windows CR: $'\\r': command not found")

    def test_remote_script_never_overwrites_server_data(self):
        body = read("deploy/remote.sh").decode()
        self.assertIn("if [ -f data/samples.db ]", body)
        self.assertNotRegex(body, r"rm -rf\s+data", "it must never delete the data folder")

    @unittest.skipIf(shutil.which("bash") is None, "bash not available")
    def test_remote_script_parses(self):
        result = subprocess.run(["bash", "-n", os.path.join(HERE, "deploy", "remote.sh")],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def run_remote(self, app):
        """Run remote.sh in a scratch copy, with the docker steps switched off."""
        script = os.path.join(app, "deploy", "remote.sh").replace("\\", "/")
        env = dict(os.environ, DRY_RUN="1")
        return subprocess.run(["bash", script], env=env, capture_output=True, text=True)

    def scratch_app(self):
        app = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, app, True)
        os.makedirs(os.path.join(app, "deploy"))
        shutil.copy2(os.path.join(HERE, "deploy", "remote.sh"), os.path.join(app, "deploy"))
        return app

    def put(self, app, name, text):
        path = os.path.join(app, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            fh.write(text)

    def get(self, app, name):
        with open(os.path.join(app, name)) as fh:
            return fh.read()

    @unittest.skipIf(shutil.which("bash") is None, "bash not available")
    def test_the_first_move_puts_the_windows_data_in_place(self):
        app = self.scratch_app()
        self.put(app, "migrate/samples.db", "WINDOWS")
        self.put(app, "migrate/config.json", "{}")
        result = self.run_remote(app)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.get(app, "data/samples.db"), "WINDOWS")
        self.assertTrue(os.path.exists(os.path.join(app, "data", "config.json")))
        self.assertFalse(os.path.exists(os.path.join(app, "migrate")))

    @unittest.skipIf(shutil.which("bash") is None, "bash not available")
    def test_a_later_deploy_never_rolls_back_live_server_data(self):
        """The server has been recording; a stale copy from Windows must not win."""
        app = self.scratch_app()
        self.put(app, "data/samples.db", "LIVE ON THE SERVER")
        self.put(app, "migrate/samples.db", "STALE FROM WINDOWS")
        result = self.run_remote(app)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.get(app, "data/samples.db"), "LIVE ON THE SERVER")

    @unittest.skipIf(shutil.which("bash") is None, "bash not available")
    def test_a_placed_snapshot_is_marked_unproven(self):
        app = self.scratch_app()
        self.put(app, "migrate/samples.db", "WINDOWS")
        self.run_remote(app)
        self.assertTrue(os.path.exists(os.path.join(app, "data", ".unproven")))

    @unittest.skipIf(shutil.which("bash") is None, "bash not available")
    def test_a_snapshot_from_a_move_that_failed_is_replaced(self):
        """3 October: the first move placed the snapshot, then the build failed,
        so nothing ever ran on it. The retry must use the fresher copy."""
        app = self.scratch_app()
        self.put(app, "migrate/samples.db", "SNAPSHOT AT 18:08")
        self.run_remote(app)                       # placed, but never ran
        self.put(app, "migrate/samples.db", "FRESH SNAPSHOT AT 18:30")
        result = self.run_remote(app)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.get(app, "data/samples.db"), "FRESH SNAPSHOT AT 18:30")
        self.assertIn("did not finish", result.stdout)

    @unittest.skipIf(shutil.which("bash") is None, "bash not available")
    def test_a_stale_write_ahead_log_goes_with_the_replaced_snapshot(self):
        """Left behind, SQLite would replay it onto the new file and corrupt it."""
        app = self.scratch_app()
        self.put(app, "data/samples.db", "OLD")
        self.put(app, "data/samples.db-wal", "OLD LOG")
        self.put(app, "data/.unproven", "")
        self.put(app, "migrate/samples.db", "NEW")
        self.run_remote(app)
        self.assertEqual(self.get(app, "data/samples.db"), "NEW")
        self.assertFalse(os.path.exists(os.path.join(app, "data", "samples.db-wal")))

    def test_data_only_becomes_live_once_the_container_has_answered(self):
        body = read("deploy/remote.sh").decode()
        answered = body.index("answering inside the container")
        cleared = body.index("rm -f data/.unproven")
        self.assertLess(answered, cleared, "the mark must only go once it has run on the data")
        gave_up = body.index("did not answer within")
        self.assertLess(cleared, gave_up, "the failure path must leave the mark in place")

    @unittest.skipIf(shutil.which("bash") is None, "bash not available")
    def test_env_keeps_other_settings_and_does_not_repeat_ids(self):
        app = self.scratch_app()
        self.put(app, ".env", "TZ=Australia/Sydney\nHOST_UID=1\nHOST_GID=1\n")
        self.run_remote(app)
        self.run_remote(app)
        lines = self.get(app, ".env").split()
        self.assertIn("TZ=Australia/Sydney", lines)
        self.assertEqual(sum(1 for l in lines if l.startswith("HOST_UID=")), 1)
        self.assertNotIn("HOST_UID=1", lines, "stale ids from another account were kept")

    def test_deploy_scripts_are_plain_ascii(self):
        """Windows PowerShell 5.1 misreads UTF-8 without a byte-order mark."""
        for name in ("deploy-linux.ps1", "deploy/recording.ps1"):
            body = read(name)
            self.assertEqual([b for b in body if b > 127], [], name)

    def test_a_failed_move_checks_something_is_recording(self):
        """Not "restart what it stopped" - on 3 October that was nothing, because
        the Windows service had already died, and the failed move left nothing
        recording. It must check the outcome instead."""
        # Line endings normalised: .gitattributes checks .ps1 out with Windows
        # endings, so a search for "\n" alone passed here and failed in a clone.
        body = read("deploy-linux.ps1").decode().replace("\r\n", "\n")
        catch = body[body.index("catch {\n    Fail"):]
        self.assertIn("Ensure-Recording", catch)
        self.assertNotIn("stoppedService", body)
        self.assertIn('. (Join-Path $PSScriptRoot "deploy\\recording.ps1")', body)

    def test_ensure_recording_checks_the_dashboard_not_the_service(self):
        body = read("deploy/recording.ps1").decode()
        self.assertIn("127.0.0.1:5000/api/live", body)
        self.assertIn("sampler.running", body)
        self.assertIn("Start-HandCopy", body.split("function Ensure-Recording")[1])


class ContainerSettingsTests(unittest.TestCase):
    """Settings that, if wrong, make the dashboard quietly produce wrong bills."""

    def compose(self):
        return read("docker-compose.yml").decode()

    def dockerfile(self):
        return read("Dockerfile").decode()

    def test_it_runs_on_local_time_not_utc(self):
        # Day boundaries and peak windows are local; UTC puts them 13 hours out.
        # Checks the package is INSTALLED, not merely mentioned - the word also
        # appears in a comment, which once let a missing package pass.
        installs = re.search(r"apt-get install([^&]*)&&", self.dockerfile().replace("\\\n", " "))
        self.assertIsNotNone(installs, "no apt-get install line")
        self.assertIn("tzdata", installs.group(1).split(),
                      "without tzdata TZ is silently ignored")
        self.assertIn("TZ=Pacific/Auckland", self.dockerfile())
        self.assertIn("TZ=${TZ:-Pacific/Auckland}", self.compose())

    def test_the_build_fails_if_the_time_zone_is_ignored(self):
        self.assertIn("is being ignored", self.dockerfile())

    def test_the_build_runs_the_test_suite(self):
        self.assertIn("python -m unittest discover -s tests", self.dockerfile())

    def test_it_does_not_take_the_trading_bots_port(self):
        ports = re.findall(r'"(\d+):\d+"', self.compose())
        self.assertTrue(ports, "no port mapping found")
        self.assertNotIn("5000", ports, "port 5000 on the host belongs to the trading bot")

    def test_the_data_lives_outside_the_image(self):
        self.assertIn("./data:/app/data", self.compose())
        self.assertIn("DASHBOARD_CONFIG=/app/data/config.json", self.compose())

    def test_the_live_data_is_never_baked_into_the_image(self):
        ignored = read(".dockerignore").decode().split()
        for name in ("data/", "config.json", ".venv/"):
            self.assertIn(name, ignored)

    def test_it_comes_back_after_a_crash_or_reboot(self):
        self.assertIn("restart: unless-stopped", self.compose())

    def test_docker_stop_reaches_the_app(self):
        self.assertIn("init: true", self.compose())


class ConfigLocationTests(unittest.TestCase):
    def test_the_config_path_can_be_moved_into_the_data_volume(self):
        code = ("import os; os.environ['DASHBOARD_CONFIG']='/app/data/config.json'; "
                "import app.config as c; print(c.CONFIG_PATH)")
        result = subprocess.run([sys.executable, "-c", code], cwd=HERE,
                                capture_output=True, text=True)
        self.assertEqual(result.stdout.strip(), "/app/data/config.json", result.stderr)

    def test_without_the_override_it_stays_beside_the_app(self):
        env = {k: v for k, v in os.environ.items() if k != "DASHBOARD_CONFIG"}
        result = subprocess.run([sys.executable, "-c", "import app.config as c; print(c.CONFIG_PATH)"],
                                cwd=HERE, env=env, capture_output=True, text=True)
        self.assertEqual(result.stdout.strip(), os.path.join(HERE, "config.json"))


class SignalTests(unittest.TestCase):
    def test_sigterm_is_turned_into_a_clean_shutdown(self):
        import signal
        sys.path.insert(0, HERE)
        import server
        previous = signal.getsignal(signal.SIGTERM)
        try:
            server.install_signal_handlers()
            handler = signal.getsignal(signal.SIGTERM)
            self.assertIs(handler, server._stop_on_sigterm)
            with self.assertRaises(KeyboardInterrupt):
                handler(signal.SIGTERM, None)
        finally:
            signal.signal(signal.SIGTERM, previous)


if __name__ == "__main__":
    unittest.main(verbosity=2)
