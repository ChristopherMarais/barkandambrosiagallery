"""Made-up samples on the staging site (docs/staging.md): only there, only made up, and gone again when it is prepared."""
from io import StringIO

from django.conf import settings
from django.core.management import CommandError, call_command
from django.test import SimpleTestCase, TestCase, override_settings

from beetlesgallery.beetles_app.models import Beetles
from beetlesgallery.beetles_app.models import Taxon as Species
from beetlesgallery.lab.models import LabTable, Load, Person, Sample, Update
from beetlesgallery.lab.testing import make_sample, person
from beetlesgallery.lab.visible import visible_samples


def fill():
    call_command("made_up_samples", stdout=StringIO())


def image(specimen, name):
    genus, species = name.split()
    taxon = Species.objects.filter(scientific_name=name).first() or Species.add_root(
        valid_species_id=f"made-up-{name}", scientific_name=name, genus=genus, species=species)
    return Beetles.objects.create(depicts_specimen=specimen, depicts_valid_name_id=taxon.valid_species_id)


class NowhereElseTests(TestCase):
    def test_a_real_site_refuses(self):
        with self.assertRaisesMessage(CommandError, "staging site or your own computer"):
            fill()
        self.assertFalse(Load.objects.exists())

    @override_settings(STAGING=True)
    def test_samples_that_are_there_are_left_alone(self):
        make_sample(locality="was here")
        with self.assertRaisesMessage(CommandError, "samples here already"):
            fill()
        self.assertEqual(Sample.objects.get().locality, "was here")


@override_settings(STAGING=True, STAGING_ACCOUNT="stagedtesting", STAGING_PASSWORD="made-up")
class OnStagingTests(TestCase):
    def test_a_database_without_images_or_species(self):
        fill()
        self.assertGreater(Sample.objects.count(), 100)

    def test_there_is_something_of_everything(self):
        for n in range(1, 13):
            image(f"Vial_{n:05}", f"Madeupus species{n:02}")
        fill()
        samples = Sample.objects.filter(gone_since=None)
        self.assertTrue(samples.filter(uffeIsPublic=0).exists())
        self.assertTrue(samples.filter(uffeDaysUntilPublic__gt=0).exists())
        self.assertTrue(samples.filter(taxon__taxonRank="genus").exists())
        self.assertTrue(samples.filter(collected_from=None).exists())
        self.assertTrue(Sample.objects.exclude(gone_since=None).exists())
        self.assertEqual(set(Update.objects.filter(table="resources").values_list("kind", flat=True)), {"added", "updated", "gone"})
        self.assertEqual(Person.objects.filter(userID="cexample").count(), 2)
        few, all_of_them = person("few", "samples_browse"), person("all", "samples_private")
        self.assertLess(visible_samples(few).count(), visible_samples(all_of_them).count())

    def test_specimens_with_images_get_a_sample_of_the_same_species(self):
        image("Vial_00012", "Madeupus primus")
        image("UFFE 034", "Madeupus secundus")
        image("MUSEUM 56", "Madeupus tertius")
        fill()
        self.assertIn("Madeupus primus", Sample.objects.filter(uffeVialID=12).values_list("scientificName", flat=True))
        self.assertEqual(Sample.objects.get(uffeID=34).scientificName, "Madeupus secundus")
        self.assertFalse(Sample.objects.filter(uffeVialID=56).exists() or Sample.objects.filter(uffeID=56).exists())

    def test_everybody_and_every_place_is_an_example(self):
        fill()
        for field in ("recordedBy", "identifiedBy", "recordEnteredBy", "locality", "stateProvince", "storageLocation"):
            self.assertEqual([value for value in Sample.objects.values_list(field, flat=True) if "xample" not in value], [], field)

    def test_preparing_staging_takes_them_away_and_they_come_back_the_same(self):
        def numbers():
            return list(Sample.objects.order_by("uffeID").values_list("uffeID", "uffeVialID", "locality", "eventDate"))
        fill()
        before = numbers()
        call_command("staging_prepare", stdout=StringIO())
        self.assertEqual([model.__name__ for model in [*LabTable.__subclasses__(), Load, Update] if model.objects.exists()], [])
        fill()
        self.assertEqual(numbers(), before)


class TheScriptsTests(SimpleTestCase):
    def test_they_come_after_staging_is_prepared_and_can_never_stop_a_deploy(self):
        for script in ("staging_deploy.sh", "staging_refresh.sh"):
            lines = (settings.BASE_DIR / "scripts" / script).read_text().splitlines()
            prepare = next(n for n, line in enumerate(lines) if line.endswith("staging_prepare"))
            fill_them = next(n for n, line in enumerate(lines) if "made_up_samples" in line)
            self.assertGreater(fill_them, prepare, script)
            self.assertIn("|| true", lines[fill_them], script)
