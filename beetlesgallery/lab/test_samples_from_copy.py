"""Bringing back only the samples from a backup (scripts/samples_from_copy.sh, docs/backups.md): the script with stand-ins for Docker, and its SQL on real tables."""
import re

from django.apps import apps
from django.conf import settings
from django.contrib.auth.models import User
from django.db import connection
from django.test import TestCase

from beetlesgallery.beetles_app.test_backup_script import JobOnTheServerCase

from .models import Download, Name, SwitchDay, Update

SCRIPT = (settings.BASE_DIR / "scripts" / "samples_from_copy.sh").read_text(encoding="utf-8")
COUNTERS = re.search(r'echo "(create temp table counters .+;)"', SCRIPT)[1]
KEY = re.search(r'echo "(set local .+;)"', SCRIPT)[1]
AFTER_THE_DATA = SCRIPT.split("<<'SQL'\n")[1].split("\nSQL\n")[0]
SAMPLES = "COPY public.lab_vial (id, number) FROM stdin;\n1\t12\n\\.\n"


class ScriptTests(JobOnTheServerCase):
    def setUp(self):
        super().setUp()
        self.home, self.loaded = self.root / "home", self.root / "loaded.sql"
        self.home.mkdir()

    def bring_back(self, samples=5, fails="nothing", exit_code=1):
        """What it says and its exit code. `fails`: the word in the call to Docker that goes wrong."""
        self.program("docker", f'''case "$*" in *"{fails}"*) exit {exit_code};; esac
        case "$*" in
            *"count(*) from lab_sample"*) echo {samples};;
            *string_agg*) echo "lab_sample, lab_vial";;
            *"-d the_copy "*"select number from lab_vial"*) printf '12\\n13\\n';;
            *"-d beetles_db "*"select number from lab_vial"*) printf '12\\n13\\n14\\n112\\n';;
            *"-Fc beetles_db"*) echo "the whole database as it is now";;
            *"--data-only --table=lab_* --exclude-table=lab_download* the_copy"*) printf '{SAMPLES.replace(chr(92), chr(92) * 2)}';;
            *"--single-transaction -f -"*) cat > "{self.loaded}";;
        esac''')
        self.loaded.unlink(missing_ok=True)
        done = self.run_on_the_server(SCRIPT, HOME=str(self.home), TMPDIR=str(self.root))
        self.assertEqual(list(self.root.glob("tmp.*")), [], "the samples stay behind in a file")
        return done.returncode, done.stdout

    def test_the_samples_of_the_copy_take_the_place_of_those_on_the_site(self):
        code, said = self.bring_back()
        self.assertEqual(code, 0)
        loaded = self.loaded.read_text()
        self.assertTrue(loaded.startswith(f"{COUNTERS}\n{KEY}\ntruncate lab_sample, lab_vial;\n{SAMPLES}set search_path"), loaded)
        self.assertTrue(loaded.endswith(f"{AFTER_THE_DATA}\nanalyze lab_sample, lab_vial;\n"), loaded)
        load = self.calls.read_text().splitlines()[-1]
        self.assertIn(" -d beetles_db -q -v ON_ERROR_STOP=1 --single-transaction -f -", load)   # all of it, or nothing
        self.assertIn("✅", said)

    def test_first_the_copy_gets_the_tables_of_the_site_and_the_database_goes_into_a_file(self):
        self.bring_back()
        calls = self.calls.read_text()
        order = ["-e POSTGRES_DB=the_copy web sh -c", "count(*) from lab_sample", "-Fc beetles_db", "--data-only", "--single-transaction"]
        self.assertEqual([calls.index(step) for step in order], sorted(calls.index(step) for step in order))
        [before] = self.home.iterdir()
        self.assertRegex(before.name, r"^before_\d\d-\d\d_\d{4}\.dump$")
        self.assertEqual((before.read_text(), oct(before.stat().st_mode)[-3:]), ("the whole database as it is now\n", "600"))

    def test_it_names_the_vials_that_were_added_since_the_copy(self):
        self.assertTrue(self.bring_back()[1].rstrip().endswith(": 14 112"))

    def test_nothing_reaches_the_site_when_something_goes_wrong_before(self):
        for what in ({"samples": 0}, {"fails": "run migrate"}, {"fails": "count(*)"}, {"fails": "-Fc beetles_db"}, {"fails": "--data-only"}):
            with self.subTest(**what):
                code, said = self.bring_back(**what)
                self.assertNotEqual(code, 0)
                self.assertNotIn("✅", said)
                self.assertFalse(self.loaded.exists())

    def test_it_does_not_say_that_all_is_well_when_the_site_does_not_take_them(self):
        code, said = self.bring_back(fails="--single-transaction", exit_code=3)
        self.assertNotEqual(code, 0)
        self.assertNotIn("✅", said)


class AfterTheDataTests(TestCase):
    """What the script does with the tables that the site has now, and after the rows of the copy are in."""

    def test_every_table_of_samples_but_the_record_of_downloads(self):
        Update.objects.create(table="vial", number=1, kind="updated")
        Download.objects.create(kind="table", samples=1, private=1)
        with connection.cursor() as cursor:
            cursor.execute(re.search(r'^TABLES=\$\(ask the_copy "(.+)"\)$', SCRIPT, re.M)[1])
            [[tables]] = cursor.fetchall()
            self.assertEqual({model._meta.db_table for model in apps.get_app_config("lab").get_models()} ^ {*tables.split(", ")}, {Download._meta.db_table})
            cursor.execute(f"set constraints all immediate; {KEY} truncate {tables}")   # without the key the database keeps what was written down
        self.assertEqual((Update.objects.count(), Download.objects.count()), (0, 1))

    def run_it(self, before="", after=""):
        with connection.cursor() as cursor:
            for sql in (COUNTERS, before, AFTER_THE_DATA, after):
                if sql:
                    cursor.execute(sql)
            return cursor.fetchall() if after else None

    def test_what_somebody_did_stays_when_the_account_is_gone(self):
        here, gone = User.objects.create_user("here"), User.objects.create_user("gone")
        for by in (here, gone, None):
            Update.objects.create(table="vial", number=1, kind="updated", why=f"by {by}", by=by)
        Name.objects.create(name="Xyleborus", decided_by=gone)
        SwitchDay.objects.create(by=gone)
        self.run_it(before=f"delete from auth_user where id = {gone.pk}")   # so the rows still point to it, as after loading the copy
        self.assertEqual(dict(Update.objects.values_list("why", "by")), {"by here": here.pk, "by gone": None, "by None": None})
        self.assertEqual((Name.objects.get().decided_by_id, SwitchDay.objects.get().by_id), (None, None))
        self.assertEqual((Update.objects.get(why="by gone").by_name, SwitchDay.objects.get().by_name), ("gone", "gone"))
        connection.check_constraints()

    def test_no_counter_goes_back(self):
        where = "select setval(pg_get_serial_sequence('lab_vial', 'id'), {})"
        now = "select last_value from lab_vial_id_seq"
        with connection.cursor() as cursor:
            cursor.execute(where.format(700))
        self.assertEqual(self.run_it(before=where.format(500), after=now), [(700,)])   # the copy is from before the last 200
        with connection.cursor() as cursor:
            cursor.execute("drop table counters")
        self.assertEqual(self.run_it(before=where.format(900), after=now), [(900,)])   # or the site had fewer
