"""Made-up samples on the staging site (docs/staging.md): only there, only made up, and gone again when it is prepared."""
from io import StringIO

from django.apps import apps
from django.conf import settings
from django.core.management import CommandError, call_command
from django.db.models import Count
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from beetlesgallery.beetles_app.models import Beetles
from beetlesgallery.beetles_app.models import Taxon as Species
from beetlesgallery.lab import storage
from beetlesgallery.lab.models import Event, Load, Name, Sample, Update, Vial
from beetlesgallery.lab.rows import all_rows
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
        self.assertEqual(Event.objects.get().locality, "was here")


@override_settings(STAGING=True, STAGING_ACCOUNT="stagedtesting", STAGING_PASSWORD="made-up")
class OnStagingTests(TestCase):
    def test_a_database_without_images_or_species(self):
        fill()
        self.assertGreater(Sample.objects.count(), 100)

    def test_there_is_something_of_everything(self):
        for n, letter in enumerate("bcdfghjklmnp", 1):
            image(f"Vial_{n:05}", f"Madeupus species{letter}")
        fill()
        self.assertTrue(Vial.objects.filter(public_from=None).exists())
        self.assertTrue(Vial.objects.filter(public_from__gt=timezone.now()).exists())
        self.assertTrue(Vial.objects.annotate(beetles=Count("samples")).filter(beetles=2).exists())
        self.assertTrue(Event.objects.annotate(all_vials=Count("vials")).filter(all_vials__gt=1).exists())
        self.assertTrue(Event.objects.filter(first_day=None).exists())
        self.assertTrue(Sample.objects.filter(identifications__scientificName="Madeupus").exists())
        self.assertEqual(set(Name.objects.values_list("found", flat=True)), {Name.Found.SAME, Name.Found.OTHERWISE, Name.Found.NOT_FOUND})
        self.assertTrue(Sample.objects.exclude(gone_since=None).exists())
        self.assertEqual(set(Update.objects.filter(table="resources").values_list("kind", flat=True)), {"updated", "gone"})
        self.assertEqual([row.values["userID"] for row in all_rows("users")].count("cexample"), 2)
        few, all_of_them = person("few", "samples_browse"), person("all", "samples_private")
        self.assertLess(visible_samples(few).count(), visible_samples(all_of_them).count())

    def test_specimens_with_images_get_a_sample_of_the_same_species(self):
        image("Vial_00012", "Madeupus primus")
        image("UFFE 034", "Madeupus secundus")
        image("MUSEUM 56", "Madeupus tertius")
        fill()
        self.assertIn("Madeupus primus", [sample.current.scientificName for sample in Vial.objects.get(number=12).samples.all()])
        self.assertEqual(Sample.objects.get(pk=34).current.scientificName, "Madeupus secundus")
        self.assertFalse(Vial.objects.filter(number=56).exists() or Sample.objects.filter(pk=56).exists())

    def test_everybody_and_every_place_is_an_example(self):
        fill()
        for field in ("vial__event__recordedBy", "identifications__identifiedBy", "entered_by", "vial__event__locality",
                      "vial__event__stateProvince", "vial__storageLocation"):
            self.assertEqual([value for value in Sample.objects.values_list(field, flat=True) if value and "xample" not in value], [], field)

    def test_there_is_something_to_see_in_storage(self):
        """A box with vials, one that is empty, a museum, a name that is not on the list yet, and samples without a place."""
        for n, letter in enumerate("bcdfghjklmnp", 1):   # vials with a small number, which is in none of the boxes
            image(f"Vial_{n:05}", f"Madeupus species{letter}")
        fill()
        here, others, nowhere = storage.count(Sample.objects.filter(gone_since=None))
        boxes = {place.name: here[pk] for pk, place in storage.Places().all.items()}
        self.assertEqual(([*others], boxes["Box 4"]), (["Example institute"], 0))
        self.assertTrue(all((boxes["Box 1"], boxes["Box 3"], boxes["Freezer 2"], boxes["Example museum"], nowhere)), boxes)

    def test_preparing_staging_takes_them_away_and_they_come_back_the_same(self):
        def numbers():
            return list(Sample.objects.order_by("id").values_list("id", "vial__number", "vial__event__locality", "vial__event__eventDate"))
        fill()
        before = numbers()
        call_command("staging_prepare", stdout=StringIO())
        self.assertEqual([model.__name__ for model in apps.get_app_config("lab").get_models() if model.objects.exists()], [])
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
