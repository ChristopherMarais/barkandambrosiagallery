"""The script of the nightly backup (.github/workflows/nightly-backup.yml), run with stand-ins for Docker and rclone, and what docs/backups.md says."""
import re
import subprocess

from django.conf import settings

from .test_backup_script import WORKFLOWS, JobOnTheServerCase

THE_DATABASE = "all of the database\nto its last line"


class NightlyBackupTests(JobOnTheServerCase):
    def setUp(self):
        super().setUp()
        self.dropbox, self.work = self.root / "dropbox", self.root / "tmp"
        self.dropbox.mkdir()
        self.work.mkdir()

    def night(self, dump_exit=0, read_exit=0, copy=None, day="12-31"):
        """What the job says and its exit code. Docker's stand-in keeps what is read again, and who can open the folder meanwhile."""
        (self.root / "database").write_text(THE_DATABASE)
        self.program("date", f"echo {day}")
        self.program("docker", f'''case "$*" in
            *pg_dump*) stat -c %a "{self.work}"/* > "{self.root}/open_to.txt"; cat "{self.root}/database"; exit {dump_exit};;
            *pg_restore*) cat > "{self.root}/read_again.txt"; exit {read_exit};;
        esac''')
        self.program("rclone", copy or f'cp "$2" "{self.dropbox}/$(basename "$3")"')
        done = self.run_script("nightly-backup.yml", TMPDIR=str(self.work))
        self.assertEqual(list(self.work.iterdir()), [], "something with people's data stays on the server")
        return done.returncode, done.stdout

    def in_dropbox(self):
        return {file.name: file.read_text() for file in self.dropbox.iterdir()}

    def test_the_whole_database_goes_to_dropbox_under_the_name_of_the_day(self):
        self.assertEqual(self.night(), (0, "✅ The database is in Dropbox: nightly/database_12-31.dump\n"))   # anybody can read that on GitHub
        self.assertEqual(self.in_dropbox(), {"database_12-31.dump": THE_DATABASE})
        date, dump, read, copy = self.calls.read_text().splitlines()
        self.assertEqual(date, "date -u +%m-%d")
        self.assertTrue(dump.endswith(" exec -T db nice -n 19 pg_dump -U beetles_user -Fc beetles_db"), dump)   # no table is left out
        self.assertTrue(copy.endswith(" dropbox:Bark_Beetle_Images/barkandambrosiagallery_backups/nightly/database_12-31.dump"), copy)
        self.assertEqual((self.root / "read_again.txt").read_text(), THE_DATABASE)
        self.assertEqual((self.root / "open_to.txt").read_text().strip(), "700")

    def test_a_year_later_the_same_day_takes_its_place_and_nothing_else_goes(self):
        for name in ("database_12-30.dump", "database_12-31.dump"):
            (self.dropbox / name).write_text("a year old")
        self.night()
        self.assertEqual(self.in_dropbox(), {"database_12-30.dump": "a year old", "database_12-31.dump": THE_DATABASE})
        script = (WORKFLOWS / "nightly-backup.yml").read_text(encoding="utf-8")
        self.assertEqual(re.findall(r"rclone (\w+)", script), ["copyto"])   # never delete, sync or move

    def test_what_is_not_whole_never_takes_the_place_of_an_old_copy(self):
        for what in ({"dump_exit": 1}, {"read_exit": 1}):
            with self.subTest(**what):
                (self.dropbox / "database_12-31.dump").write_text("a year old")
                code, said = self.night(**what)
                self.assertEqual((code, said[:1]), (1, "❌"))
                self.assertEqual(self.in_dropbox(), {"database_12-31.dump": "a year old"})

    def test_it_goes_red_when_dropbox_does_not_take_it(self):
        self.assertEqual(self.night(copy="exit 1"), (1, "❌ The copy did not reach Dropbox\n"))

    def test_the_document_and_both_jobs_name_the_same_places(self):
        nightly, weekly, guide = ((settings.BASE_DIR / name).read_text(encoding="utf-8")
                                  for name in (".github/workflows/nightly-backup.yml", ".github/workflows/backup.yaml", "docs/backups.md"))
        folder = re.search(r'rclone copyto "\$WORK/\$COPY" "(.+)/\$COPY"', nightly)[1]
        self.assertIn(f'NIGHTLY="{folder}"\n', weekly)
        self.assertIn(f'rclone copyto "{folder}/database_$DAY.dump" ~/the_copy.dump\n', guide)
        for script in re.findall(r"^bash (scripts/\S+)", guide, re.M):
            self.assertTrue((settings.BASE_DIR / script).exists(), script)
        for commands in re.findall(r"```bash\n(.*?)```", guide, re.S):
            read = subprocess.run(["bash", "-n"], input=commands, capture_output=True, text=True)
            self.assertEqual((read.returncode, read.stderr), (0, ""), commands)
