"""Shared publicly: nothing personal goes out, and it works in anyone's folder.

The values this guards against are the KIND of thing that must not leak - a
real home-network address, a username - never the real ones themselves, which
would publish them in this file.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(HERE, "tools"))

import check_public  # noqa: E402


def read(name):
    with open(os.path.join(HERE, name), encoding="utf-8") as fh:
        return fh.read()


# Fake examples for the checker to catch, assembled at runtime so that this file
# itself contains none of them - otherwise the check would flag its own tests,
# and a check that always fails is one nobody runs.
DOT = "."
FAKE_HOME = DOT.join(["192", "168", "7", "23"])
FAKE_TEN = DOT.join(["10", "1", "2", "3"])
FAKE_172 = DOT.join(["172", "20", "0", "4"])
FAKE_OTHER = DOT.join(["192", "168", "0", "9"])
FAKE_EMAIL = "someone" + "@" + "somewhere.co.nz"
FAKE_SHORT_EMAIL = "a" + "@" + "b.com"
FAKE_FOLDER = "C:" + "\\" + "Users" + "\\" + "someone" + "\\" + "AppData"


class CheckPublicTests(unittest.TestCase):
    def check(self, path, text, also=()):
        return check_public.findings_for(path, text, also)

    def test_settings_and_readings_are_never_published(self):
        for path in ("config.json", "config.json.bak", "data/samples.db",
                     "samples-before-x.backup.db", "deploy-linux.local.ps1", ".env",
                     "id_ed25519"):
            self.assertTrue(self.check(path, "anything"), path)

    def test_a_real_home_address_is_caught(self):
        self.assertTrue(self.check("app/x.py", 'host = "%s"' % FAKE_HOME))
        self.assertTrue(self.check("app/x.py", "box at " + FAKE_TEN))
        self.assertTrue(self.check("app/x.py", FAKE_172))

    def test_the_placeholders_the_docs_use_are_fine(self):
        self.assertEqual(self.check("README.md", "e.g. 192.168.1.100 or 192.168.1.50"), [])
        self.assertEqual(self.check("tests/t.py", 'host = "10.0.0.1"'), [])

    def test_public_internet_addresses_are_not_flagged(self):
        self.assertEqual(self.check("README.md", "version 3.10.11 and 8.8.8.8"), [])

    def test_email_addresses_are_caught_but_example_ones_are_fine(self):
        self.assertTrue(self.check("README.md", "mail me at " + FAKE_EMAIL))
        self.assertEqual(self.check("README.md", "e.g. you@example.com"), [])

    def test_windows_user_folders_are_caught(self):
        self.assertTrue(self.check("notes.md", FAKE_FOLDER + "\\Local"))

    def test_extra_words_are_caught_without_being_written_down(self):
        self.assertTrue(self.check("README.md", "Built by Someone", also=["someone"]))
        self.assertEqual(self.check("README.md", "Built by Someone"), [])

    def test_bundled_third_party_files_are_not_judged(self):
        self.assertEqual(self.check("static/vendor/chart.umd.min.js",
                                    FAKE_SHORT_EMAIL + " " + FAKE_OTHER), [])

    def test_a_real_commit_email_is_refused(self):
        """Every commit carries it, and it is published with the code."""
        self.assertTrue(check_public.identity_problems("someone" + "@" + "work.co.nz"))

    def test_no_commit_email_is_refused(self):
        self.assertTrue(check_public.identity_problems(""))

    def test_a_github_noreply_email_is_fine(self):
        self.assertEqual(
            check_public.identity_problems("12345+someone@users.noreply.github.com"), [])

    def test_binary_files_are_checked_by_name_only(self):
        self.assertEqual(self.check("static/icon.png", None), [])


@unittest.skipIf(shutil.which("git") is None,
                 "git is not installed - the Docker image has none, and needs none")
class HistoryTests(unittest.TestCase):
    """Emails already in the history, which checking the next commit cannot see.

    The case that prompted this: merging a pull request on GitHub's website
    signed the merge with the account's real email, after every check passed.
    """

    NOREPLY = "12345+someone@users.noreply.github.com"

    def setUp(self):
        self.repo = tempfile.mkdtemp()
        self.git("init", "-q")

    def tearDown(self):
        shutil.rmtree(self.repo, ignore_errors=True)

    def git(self, *args, author=None, committer=None):
        env = dict(os.environ)
        env.update({"GIT_AUTHOR_NAME": "someone", "GIT_COMMITTER_NAME": "someone",
                    "GIT_AUTHOR_EMAIL": author or self.NOREPLY,
                    "GIT_COMMITTER_EMAIL": committer or self.NOREPLY})
        subprocess.run(["git", "-c", "commit.gpgsign=false"] + list(args), cwd=self.repo,
                       env=env, check=True, capture_output=True)

    def commit(self, **who):
        self.git("commit", "-q", "--allow-empty", "-m", "x", **who)

    def test_an_empty_repository_has_no_problems(self):
        self.assertEqual(check_public.history_problems(self.repo), [])

    def test_private_addresses_throughout_are_fine(self):
        self.commit()
        self.commit()
        self.assertEqual(check_public.history_problems(self.repo), [])

    def test_a_real_author_email_in_the_history_is_caught(self):
        self.commit()
        self.commit(author=FAKE_EMAIL)
        problems = check_public.history_problems(self.repo)
        self.assertEqual(len(problems), 1)
        self.assertIn(FAKE_EMAIL, problems[0])
        self.assertIn("author", problems[0])

    def test_a_real_committer_email_is_caught_too(self):
        self.commit(committer=FAKE_EMAIL)
        problems = check_public.history_problems(self.repo)
        self.assertEqual(len(problems), 1)
        self.assertIn("committer", problems[0])

    def test_a_website_merge_is_fine_once_github_keeps_the_email_private(self):
        # GitHub commits web merges as noreply@github.com; the author is the
        # account, which is fine once its email is set to private.
        self.commit(committer="noreply" + "@" + "github.com")
        self.assertEqual(check_public.history_problems(self.repo), [])

    def test_other_branches_are_checked_not_just_the_current_one(self):
        self.commit()
        self.git("checkout", "-q", "-b", "side")
        self.commit(author=FAKE_EMAIL)
        self.git("checkout", "-q", "-")
        self.assertTrue(check_public.history_problems(self.repo))


class IgnoreListTests(unittest.TestCase):
    def test_personal_files_are_kept_out_of_git(self):
        ignored = read(".gitignore").split()
        for entry in ("config.json", "data/", "*.db", "deploy-linux.local.ps1", "legacy/", ".env"):
            self.assertIn(entry, ignored, entry)

    def test_personal_files_are_kept_out_of_the_docker_image(self):
        ignored = read(".dockerignore").split()
        for entry in ("config.json", "data/", "deploy-linux.local.ps1", ".env"):
            self.assertIn(entry, ignored, entry)


class ExampleSettingsTests(unittest.TestCase):
    """A new SigenStor owner starts from these, so they must be the proven map."""

    def setUp(self):
        self.example = json.loads(read("config.example.json"))
        self.registers = self.example["inverter"]["registers"]

    def test_it_ships_the_proven_sigenergy_registers(self):
        self.assertEqual(self.example["inverter"]["device_id"], 247)
        self.assertEqual(self.registers["grid_import_kwh"]["address"], 30216)
        self.assertEqual(self.registers["grid_export_kwh"]["address"], 30220)

    def test_they_are_read_as_whole_64_bit_values(self):
        for name in ("grid_import_kwh", "grid_export_kwh"):
            self.assertEqual(self.registers[name]["words"], 4, name)
            self.assertAlmostEqual(self.registers[name]["scale"], 0.01)

    def test_it_does_not_point_at_the_inverters_clock(self):
        # 30000 is a Unix timestamp; read as energy it looks like 17.9 million kWh.
        for spec in self.registers.values():
            self.assertNotEqual(spec["address"], 30000)


class PortabilityTests(unittest.TestCase):
    """It has to work wherever someone clones it, under whatever folder name."""

    def test_the_deploy_script_holds_no_box_address_or_username(self):
        script = read("deploy-linux.ps1")
        self.assertNotRegex(script, r'\$LinuxHost\s*=\s*"\d', "a box address is hard-coded")
        self.assertNotRegex(script, r'\$LinuxUser\s*=\s*"[a-z]', "a username is hard-coded")
        self.assertIn("deploy-linux.local.ps1", script)

    def test_copies_are_found_by_this_folder_not_by_its_name(self):
        self.assertNotIn("sigen-bill-app*server.py", read("deploy-linux.ps1"))
        self.assertIn('Join-Path $App "server.py"', read("deploy-linux.ps1"))
        bat = read("install-service.bat")
        self.assertNotIn("sigen-bill-app*server.py", bat)
        self.assertIn("%~dp0server.py", bat)


class LicenceTests(unittest.TestCase):
    def test_the_bundled_chart_library_keeps_its_licence(self):
        notice = read(os.path.join("static", "vendor", "LICENSE-chart.js.txt"))
        self.assertIn("MIT License", notice)
        self.assertIn("Chart.js Contributors", notice)

    def test_the_readme_says_it_is_shared_as_is(self):
        self.assertIn("no support", read("README.md").lower())


if __name__ == "__main__":
    unittest.main(verbosity=2)
