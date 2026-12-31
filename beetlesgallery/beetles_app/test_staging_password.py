"""
The password of the staging site (docs/staging.md): it stands nowhere in the repository, the deploy puts it on the server
without saying it, and only when the owner chose one that is not public a copy of the lab's samples may be there.
"""
import stat
from io import StringIO

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import SimpleTestCase, override_settings
from django.urls import reverse

from beetlesgallery.beetles_app import areas, staging
from beetlesgallery.beetles_app.models import AccessDefault
from beetlesgallery.beetles_app.test_backup_script import JobOnTheServerCase
from beetlesgallery.beetles_app.testing import PageBehaviourCase
from beetlesgallery.lab import loading
from beetlesgallery.lab.models import Identification, Load, Sample, Update
from beetlesgallery.lab.testing import lab_file, make_sample

BASE = settings.BASE_DIR
OWN = "a-made-up-password"         # long enough
SHORT = "made-up"                  # not


def text_of(path):
    return (BASE / path).read_text(encoding="utf-8")


class WhereItStandsTests(SimpleTestCase):
    def test_nowhere_in_the_repository(self):
        self.assertIn('os.environ.get("STAGING_PASSWORD", "")', text_of("beetlesgallery/settings.py"))
        self.assertIn("\nSTAGING_PASSWORD=$(openssl rand -hex 16)\n", text_of("scripts/staging_setup.sh"))
        for path in ("docs/staging.md", "docs/wiki/Staging.md", "scripts/staging_setup.sh", "beetlesgallery/beetles_app/staging.py"):
            with self.subTest(path):
                self.assertNotRegex(text_of(path), r"stagedtesting\W+/")   # "stagedtesting / the password"

    def test_the_workflow_sends_it_along_and_does_not_write_it_into_the_commands(self):
        workflow = text_of(".github/workflows/deploy-staging.yml")
        self.assertIn("STAGING_PASSWORD: ${{ secrets.STAGING_PASSWORD }}", workflow)
        self.assertIn("envs: STAGING_PASSWORD\n", workflow)
        self.assertNotIn("STAGING_PASSWORD", workflow.split("script: |", 1)[1])

    def test_the_deploy_puts_it_there_before_it_is_used(self):
        deploy = text_of("scripts/staging_deploy.sh")
        self.assertLess(deploy.index("bash scripts/staging_password.sh"), deploy.index("staging_prepare"))
        self.assertLess(deploy.index("STAGING=1' .env.staging"), deploy.index("bash scripts/staging_password.sh"))


class TheScriptTests(JobOnTheServerCase):
    def setUp(self):
        super().setUp()
        self.file = self.root / "barkandambrosiagallery" / ".env.staging"
        self.before = f"STAGING=1\nSTAGING_PASSWORD={SHORT}\nSITE_URL=https://staging.example.org"   # and no new line at the end
        self.file.write_text(self.before)

    def send(self, password):
        script = "cd /opt/barkandambrosiagallery\n" + text_of("scripts/staging_password.sh")
        return self.run_on_the_server(script, STAGING_PASSWORD=password)

    def test_it_takes_the_place_of_the_old_one(self):
        for password in (OWN, "Another.one_of-16"):
            done = self.send(password)
            self.assertEqual((done.returncode, done.stderr), (0, ""))
            self.assertEqual(self.file.read_text(), f"STAGING=1\nSITE_URL=https://staging.example.org\nSTAGING_PASSWORD={password}\n")
            self.assertNotIn(password, done.stdout)
        self.assertEqual(stat.S_IMODE(self.file.stat().st_mode), 0o600)
        self.assertEqual([path.name for path in self.file.parent.iterdir()], [".env.staging"])

    def test_without_one_everything_stays(self):
        self.assertEqual(self.send("").returncode, 0)
        self.assertEqual(self.file.read_text(), self.before)

    def test_what_it_does_not_take(self):
        for password in ("x" * 15, "with a space in it", "with$(a command)in-it", "a-new-line-in-it\nSTAGING=0", "\u00e9" * 16, "quote'quote'quote'"):
            with self.subTest(password):
                done = self.send(password)
                self.assertEqual(done.returncode, 1)
                self.assertIn("16 or more letters", done.stdout)
                self.assertNotIn(password, done.stdout + done.stderr)
                self.assertEqual(self.file.read_text(), self.before)
                self.assertEqual([path.name for path in self.file.parent.iterdir()], [".env.staging"])


class StagingCase(PageBehaviourCase):
    """A staging site, whose password each test chooses."""

    def prepare(self, password=OWN):
        out = StringIO()
        with override_settings(STAGING=True, STAGING_ACCOUNT="stagedtesting", STAGING_PASSWORD=password):
            call_command("staging_prepare", stdout=out)
        return out.getvalue()

    def of_the_lab(self):
        """A sample as after loading a copy of the lab's database, with an update that nobody can take back."""
        sample = make_sample(12, locality="was here")
        Load.objects.create(file_name="lab.sqlite", state=Load.State.LOADED)
        Update.objects.create(table="resources", number=sample.pk, kind=Update.Kind.GONE, why="ask ann@example.org")


class WhatStaysTests(StagingCase):
    def test_a_copy_of_the_lab_stays_with_a_password_of_its_own(self):
        self.of_the_lab()
        for _ in range(2):
            self.assertIn("the tables of the lab's samples kept, ", self.prepare())
        self.assertEqual((Sample.objects.count(), Load.objects.count()), (1, 1))
        self.assertEqual(Update.objects.get().why, "ask ann@example.org")   # it did not try to write there: the database would refuse

    def test_it_goes_when_anybody_may_get_in(self):
        self.of_the_lab()
        said = self.prepare(SHORT)
        self.assertIn("the tables of the lab's samples emptied, ", said)
        self.assertIn("set your own", said)
        self.assertFalse(Sample.objects.exists() or Load.objects.exists() or Update.objects.exists())

    def test_made_up_samples_make_room(self):
        with override_settings(STAGING=True, STAGING_PASSWORD=SHORT):
            call_command("made_up_samples", stdout=StringIO())
        self.assertTrue(Sample.objects.exists())
        self.prepare()
        self.assertFalse(Sample.objects.exists() or Load.objects.exists())
        with override_settings(STAGING=True, STAGING_PASSWORD=OWN):
            out = StringIO()
            call_command("made_up_samples", stdout=out)
        self.assertIn("No made-up samples", out.getvalue())
        self.assertFalse(Sample.objects.exists())

    def test_the_first_new_number_stays_far_above_the_lab_s_own(self):
        """Also after the tables were emptied: the lab's numbers are ids as well (lab, migration 0003)."""
        self.of_the_lab()
        self.prepare(SHORT)
        make_sample(13, identifiedBy="Ann Example")
        self.assertGreaterEqual(Identification.objects.get().pk, 1_000_000)

    def test_without_a_password_nobody_gets_in(self):
        self.of_the_lab()
        self.assertIn("nobody can sign in", self.prepare(""))
        self.assertFalse(get_user_model().objects.get(username="stagedtesting").has_usable_password())
        self.assertFalse(Sample.objects.exists())


class WhatThePagesSayTests(StagingCase):
    def open(self, password, name):
        self.prepare(password)
        with override_settings(STAGING=True, STAGING_ACCOUNT="stagedtesting", STAGING_PASSWORD=password):
            self.assertTrue(self.client.login(username="stagedtesting", password=password))
            page = self.client.get(reverse(name))
        self.assertEqual(page.status_code, 200)
        return page

    def test_a_copy_can_be_loaded_with_a_password_of_its_own(self):
        page = self.open(OWN, "samples_data")
        self.assertContains(page, 'id="samples-file"')
        self.assertNotContains(page, 'data-testid="not-on-staging"')
        self.assertNotContains(self.open(OWN, "samples"), "made up")
        with override_settings(STAGING=True, STAGING_PASSWORD=OWN):
            loading.receive("lab.sqlite", lab_file({"resources": [{"uffeID": 1}]}), get_user_model().objects.get(username="stagedtesting"))
        self.assertEqual(Load.objects.get().state, Load.State.CHECKING)

    def test_and_else_it_says_what_is_missing(self):
        page = self.open(SHORT, "samples_data")
        self.assertContains(page, "once the site has a private password")
        self.assertNotContains(page, 'id="samples-file"')
        self.assertContains(self.open(SHORT, "samples"), "The samples on this staging site are made up.")

    def test_samples_are_open_there_whoever_they_are_for_on_the_live_site(self):
        AccessDefault.objects.create(key=areas.SAMPLES_FOR, level=areas.NOBODY)
        self.open(OWN, "samples")
        self.assertFalse(AccessDefault.objects.filter(key=areas.SAMPLES_FOR).exists())

    def test_which_password_is_public(self):
        for on, password, public in ((True, "", True), (True, "x" * 15, True), (True, "x" * 16, False), (False, "", False)):
            with self.subTest(on=on, password=password), override_settings(STAGING=on, STAGING_PASSWORD=password):
                self.assertEqual(staging.is_public(), public)
