"""The backup's own script (.github/workflows/backup.yaml), run with stand-ins for Docker and rclone: it must say so when something did not arrive."""
import os
import shutil
import stat
import subprocess
import tempfile
import textwrap
import time
from pathlib import Path
from unittest import skipUnless

from django.test import SimpleTestCase

WORKFLOW = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "backup.yaml"
WEEKLY, MONTHLY = "0 2 * * 0", "0 1 1 * *"
WHOLE = "a table\n--\n-- PostgreSQL database dump complete\n--\n"


@skipUnless(shutil.which("bash"), "needs bash")
class BackupScriptTests(SimpleTestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        (self.root / "barkandambrosiagallery").mkdir()
        (self.root / "barkandambrosia_data" / "media").mkdir(parents=True)
        (self.root / "bin").mkdir()
        self.result = self.root / "barkandambrosiagallery" / "full_backup_result.txt"
        self.calls = self.root / "calls.txt"
        self.calls.touch()

    def program(self, name, body):
        path = self.root / "bin" / name
        path.write_text(f'#!/bin/bash\necho "{name} $*" >> "{self.calls}"\n{body}\n')
        path.chmod(path.stat().st_mode | stat.S_IEXEC)

    def backup(self, schedule=WEEKLY, by_hand="", dump=WHOLE, dump_exit=0, copy="exit 0"):
        """Its exit code and what it did, in order."""
        (self.root / "dump.sql").write_text(dump)
        self.program("docker", f'case "$*" in *pg_dump*) cat "{self.root}/dump.sql"; exit {dump_exit};; esac')
        self.program("rclone", copy)
        script = textwrap.dedent(WORKFLOW.read_text(encoding="utf-8").split("          script: |\n", 1)[1])
        script = script.replace("${{ inputs.backup_type }}", by_hand).replace("${{ github.event.schedule }}", schedule).replace("/opt/", f"{self.root}/")
        self.assertNotIn("${{", script)
        done = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=30,
                              env={**os.environ, "PATH": f"{self.root}/bin:{os.environ['PATH']}"})
        return done.returncode, self.calls.read_text().splitlines()

    def copies(self, calls):
        return [call for call in calls if call.startswith("rclone")]

    def until(self, words):
        """What runs on after the job has ended."""
        for _ in range(100):
            if self.result.exists() and self.result.read_text().startswith(words) and "notice off" in self.calls.read_text():
                return self.calls.read_text().splitlines()
            time.sleep(0.05)
        self.fail(f"never {words}")

    def test_every_week_the_database_first_and_then_the_rest_without_what_can_be_made_again(self):
        code, calls = self.backup()
        self.assertEqual(code, 0)
        database, rest = self.copies(calls)
        self.assertIn("/db_backup ", database)
        for folder in ("originals", "display", "crops", "previews"):
            self.assertIn(f"--exclude media/{folder}/**", rest)
        self.assertIn("notice off", calls[-1])

    def test_every_month_the_images_too(self):
        self.assertEqual(self.backup(schedule=MONTHLY)[0], 0)
        database, rest = self.copies(self.until("finished"))
        self.assertIn("/db_backup ", database)
        self.assertIn("--exclude media/previews/**", rest)
        for folder in ("originals", "display"):
            self.assertNotIn(folder, rest)

    def test_by_hand_what_was_chosen(self):
        self.backup(schedule="", by_hand="fast")
        self.assertFalse(self.result.exists())
        self.backup(schedule="", by_hand="full")
        self.until("finished")

    def test_it_fails_without_a_whole_dump_and_copies_nothing(self):
        for what in ({"dump_exit": 1}, {"dump": "a table\n"}, {"dump": ""}):
            with self.subTest(**what):
                self.calls.write_text("")
                code, calls = self.backup(**what)
                self.assertEqual((code, self.copies(calls)), (1, []))
                self.assertIn("notice off", calls[-1])

    def test_it_fails_when_dropbox_does_not_take_it(self):
        self.assertEqual(self.backup(copy="exit 1")[0], 1)
        self.assertEqual(self.backup(copy='case "$*" in *db_backup*) exit 0;; esac; exit 1')[0], 1)

    def test_the_next_one_says_that_the_images_did_not_arrive(self):
        self.backup(schedule=MONTHLY, copy='case "$*" in *db_backup*) exit 0;; esac; exit 1')
        self.until("failed")
        self.assertEqual(self.backup()[0], 1)

    def test_a_copy_of_the_images_that_still_runs_is_given_a_week(self):
        self.result.write_text("running 20270101_0100\n")
        self.assertEqual(self.backup()[0], 0)
        long_ago = time.time() - 8 * 24 * 3600
        os.utime(self.result, (long_ago, long_ago))
        self.assertEqual(self.backup()[0], 1)
