"""The box with the species in the forms: what is found while somebody types, and what else there is about the one in the box (elsewhere.py, names.py)."""
import re

from django.test import TestCase
from django.urls import reverse

from beetlesgallery.beetles_app.areas import BROWSE_IMAGES, SAMPLES_EDIT, TAXONOMY_BROWSE
from beetlesgallery.beetles_app.models import AreaGrant, Synonym
from beetlesgallery.beetles_app.testing import make_beetle

from . import editing, names
from .models import Identification
from .test_edit_pages import EditPageCase
from .test_elsewhere import TAXONOMY, ElsewhereCase, leads, words
from .testing import Form, make_sample, make_species, person


class SearchTests(TestCase):
    """The order of the suggestions, and names that somebody writes short."""

    def found(self, said):
        return [older or one.scientific_name for one, older in names.search(said)]

    def test_what_most_samples_are_comes_first(self):
        for name, times in (("Fictus albus", 0), ("Fictus minor", 2), ("Fictus niger", 5), ("Fictus novus", 2), ("Fictus sp. undetermined", 0)):
            make_species(name)
            for _ in range(times):
                make_sample(species=name)
        self.assertEqual(self.found("fictus"), ["Fictus sp. undetermined", "Fictus niger", "Fictus minor", "Fictus novus", "Fictus albus"])
        self.assertEqual(self.found("fict n"), ["Fictus niger", "Fictus novus"])
        for sample in Identification.objects.filter(taxon="made-up Fictus niger").values_list("sample", flat=True):   # somebody has looked at them again
            Identification.objects.filter(sample=sample).update(is_current=False)
        self.assertEqual(self.found("fictus n"), ["Fictus novus", "Fictus niger"])

    def test_what_begins_with_the_letters_comes_before_that(self):
        for name, times in (("Alius fictus", 3), ("Fictus albus", 1), ("Fictus minor", 0)):
            make_species(name)
            for _ in range(times):
                make_sample(species=name)
        self.assertEqual(self.found("fict"), ["Fictus albus", "Fictus minor", "Alius fictus"])

    def test_the_best_ten_of_many(self):
        for n in range(12):
            make_species(f"Fictus number{chr(97 + n)}")
        make_sample(species="Fictus numberl")
        self.assertEqual(self.found("fictus"), ["Fictus numberl", *(f"Fictus number{letter}" for letter in "abcdefghi")])

    def test_an_older_name_comes_after_the_names_of_now(self):
        minor, major = make_species("Fictus minor"), make_species("Fictus major")
        for name, taxon in (("Fictus mirus", major), ("Fictus mitis", minor), ("Fictus minimus", minor)):
            Synonym.objects.create(name_id=name, taxon=taxon, described_scientific_name=name, described_scientific_name_authority="Nobody, 1900")
        make_sample(species="Fictus major")
        self.assertEqual(self.found("fictus mi"), ["Fictus minor", "Fictus mirus"])
        Synonym.objects.create(name_id="Vetus", taxon=minor, described_scientific_name="Vetus unus", described_scientific_name_authority="Nobody, 1900")
        Synonym.objects.create(name_id="Vetus novus", taxon=major, described_scientific_name="Vetus unusual", described_scientific_name_authority="Nobody, 1900")
        self.assertEqual(self.found("vetus"), ["Vetus unusual", "Vetus unus"])   # what most samples are first, here too

    def test_a_name_with_its_author(self):
        make_species("Fictus minor", scientific_name_authority="Nobody, 1900")
        for said in ("Fictus minor Nobody, 1900", "fictus min (Nobody, 1900)", "Fictus minor 1900"):
            self.assertEqual(self.found(said), ["Fictus minor"], said)
        self.assertEqual(self.found("Fictus else"), [])

    def test_a_letter_with_a_point_is_the_start_of_the_genus(self):
        make_species("Fictus minor"), make_species("Alius minor falsus", species="minor", subspecies="falsus")
        self.assertEqual(self.found("F. minor"), ["Fictus minor"])
        self.assertEqual(self.found("Fict. min"), ["Fictus minor"])
        self.assertEqual(self.found("F minor"), ["Alius minor falsus", "Fictus minor"])
        self.assertEqual(self.found("A. minor"), ["Alius minor falsus"])
        self.assertEqual(self.found("N. minor"), [])

    def test_the_entry_with_exactly_this_name(self):
        minor = make_species("Fictus minor", scientific_name_authority="Nobody, 1900")
        make_species("Fictus minorella"), make_species("Alius minor falsus", species="minor", subspecies="falsus")
        for said in ("Fictus minor", " fictus  MINOR ", "Fictus minor Nobody, 1900"):
            self.assertEqual(names.entry_called(said), minor, said)
        for said in ("", " ", "Fictus", "minor", "Fictus min", "Fictus minor Nobody", "Fictus minor Else, 1900", "Alius minor", "Fictus %", "Fictus ("):
            self.assertIsNone(names.entry_called(said), said)


class AlmostTests(TestCase):
    """What is offered for a typing error."""

    def almost(self, said):
        return [one.scientific_name for one, _ in names.written_almost_like(said)]

    def test_the_most_alike_comes_first(self):
        make_species("Fictus minor"), make_species("Fictus miro"), make_species("Fictus albus")
        self.assertEqual(self.almost("Fictus minro"), ["Fictus miro", "Fictus minor"])
        self.assertEqual(self.almost("fictsu minro"), ["Fictus miro", "Fictus minor"])

    def test_not_more_than_three(self):
        for name in ("albus", "minor", "niger", "novus"):
            make_species(f"Fictus minor {name}", species="minor", subspecies=name)
        self.assertEqual(self.almost("Fictus minorr"), ["Fictus minor albus", "Fictus minor minor", "Fictus minor niger"])

    def test_a_genus_alone_is_no_species(self):
        """Also when there are samples of many species in it: they come first while somebody types, and here they are no answer."""
        make_species("Fictus sp. undetermined")
        for letter in "abcdefghijk":
            make_sample(species=f"Fictus number{letter}")
        self.assertEqual(names.meant_by("Fictu"), ["Fictus sp. undetermined"])


class BoxCase(ElsewhereCase):
    def setUp(self):
        super().setUp()
        editing.start()
        self.editor = person("editor", SAMPLES_EDIT)

    def more(self, page):
        """The line "More about ..." in a page, and its links."""
        found = re.search(r'<p [^>]*data-testid="about-asked">(.*?)</p>', page.content.decode(), re.S)
        return found and words(found[1]), leads(page, "about-asked")

    def typed(self, said, user=None, **more):
        """What comes back while somebody types: (the names on the buttons, the line under them, its links)."""
        page = self.page(user or self.editor, reverse("samples_species"), q=said, **more)
        return [one.scientific_name for one, _ in page.context["found"]], *self.more(page)


class WhileTypingTests(BoxCase):
    def test_a_whole_name(self):
        for _ in range(2):
            make_beetle(taxon=self.minor)
        make_sample(id=1, species="Fictus minor", public=False), make_sample(id=2, species="Fictus major")
        for said, found in (("fictus minor", ["Fictus minor"]), ("Fictus minor Nobody, 1900", [])):   # the second is what a button writes
            buttons, about, links = self.typed(said)
            self.assertEqual((buttons, about), (found, "More about Fictus minor: Taxonomy browser 2 images 1 sample"))
            self.assertNotIn("Nothing found", words(self.client.get(reverse("samples_species"), {"q": said}).content.decode()))
            self.assertEqual(links["Taxonomy browser"], f"{TAXONOMY}?species=made-up+Fictus+minor")
            self.assertEqual(self.images_at(self.editor, links["2 images"]), 2)
            self.assertEqual(self.list_at(self.editor, links["1 sample"]), {1})
        self.assertEqual(self.typed("Fictus minor Nobody, 1900", decide="1")[0], ["Fictus minor"])   # on Names a click on it is the answer

    def test_the_genus_as_long_as_the_rest_is_not_there(self):
        make_species("Fictus sp. undetermined"), make_species("Somewhere in Madeupini", genus="", species="")
        make_beetle(taxon=self.minor), make_beetle(taxon=make_species("Fictus major")), make_beetle(taxon=make_species("Alius unus"))
        make_sample(id=1, species="Fictus minor"), make_sample(id=2, species="Fictus sp. undetermined"), make_sample(id=3, species="Alius unus")
        for said in ("Fictus", "fictus mi", "Fictus ignotus", "Fictus sp. undetermined"):
            _, about, links = self.typed(said)
            self.assertEqual(about, "More about Fictus: Taxonomy browser 2 images 2 samples", said)
            self.assertEqual(links["Taxonomy browser"], f"{TAXONOMY}?subfamily=Madeupinae&tribe=Madeupini&genus=Fictus")
            self.assertEqual(self.images_at(self.editor, links["2 images"]), 2)
            self.assertEqual(self.list_at(self.editor, links["2 samples"]), {1, 2})
        for said in ("", "x", "Fict", "minor", "Formica rufa", "((", "a\0b"):
            self.assertIsNone(self.typed(said)[1], said)

    def test_a_genus_with_a_name_that_is_a_part_of_another_one(self):
        make_species("Novusella una"), make_species("Novus major")
        self.assertEqual(self.typed("novus")[1], "More about Novus: Taxonomy browser")

    def test_a_group_that_is_no_genus(self):
        """Its row has the name in the place of a genus too."""
        make_species("Madeupini sp. undetermined", genus="Madeupini")
        make_species("Madeupina sp. undetermined", genus="Madeupina", subtribe="Madeupina")
        for said in ("Madeupini", "Madeupini sp. undetermined", "Madeupina", "Madeupina sp. undetermined"):   # of a subtribe there is no list
            _, about, links = self.typed(said)
            self.assertEqual((about, links), ("More about Madeupini: Taxonomy browser", {
                "Taxonomy browser": f"{TAXONOMY}?subfamily=Madeupinae&tribe=Madeupini"}), said)

    def test_only_what_the_person_may_open(self):
        make_beetle(taxon=self.minor), make_sample(species="Fictus minor")
        for key, left in ((TAXONOMY_BROWSE, "1 image 1 sample"), (BROWSE_IMAGES, "Taxonomy browser 1 sample")):
            some = person(f"not {key}", SAMPLES_EDIT)
            AreaGrant.objects.create(user=some, area=key, allowed=False)
            self.assertEqual(self.typed("Fictus minor", some)[1], f"More about Fictus minor: {left}")

    def test_it_opens_beside_what_somebody_is_writing(self):
        make_beetle(taxon=self.minor), make_sample(species="Fictus minor")
        page = self.page(self.editor, reverse("samples_species"), q="Fictus minor").content.decode()
        self.assertEqual((page.count("<a "), page.count('target="_blank" rel="noopener"')), (3, 3))


class InTheFormTests(BoxCase):
    def form(self, name, sample):
        return self.page(self.editor, reverse(name, args=[sample.pk]))

    def test_what_is_in_the_box_when_the_page_opens(self):
        """That is what counts now, however it is written."""
        make_beetle(taxon=self.minor)
        sample = make_sample(vial=1, scientificName="Fictus parvus", taxon=self.minor)
        self.assertEqual(self.more(self.form("samples_edit_beetle", sample))[0], "More about Fictus minor: Taxonomy browser 1 image 1 sample")
        for page, sample in (("samples_identify", sample), ("samples_add_beetle", sample), ("samples_edit_beetle", make_sample(vial=2))):
            self.assertIsNone(self.more(self.form(page, sample))[0], page)   # nothing is in the box

    def test_and_when_it_comes_back(self):
        make_species("Alius unus")
        sample = make_sample(vial=1, species="Fictus minor")
        for typed, about in (("Alius unus", "More about Alius unus: Taxonomy browser"), ("Alius ignotus", "More about Alius: Taxonomy browser"),
                             ("Formica rufa", None), ("Fictus minor", "More about Fictus minor: Taxonomy browser 1 sample")):
            page = self.form("samples_edit_beetle", sample)
            page = self.client.post(page.request["PATH_INFO"], Form(page, "sample-form").values | {"scientificName": typed, "individualCount": "many"})
            self.assertEqual(self.more(page)[0], about, typed)

    def test_the_number_and_the_sex_come_right_after_the_species(self):
        sample = make_sample(vial=1, species="Fictus minor", individualCount=2, sex="1 f, 1 m")
        beetle = ["scientificName", "individualCount", "sex", "not-sure", "identifiedBy"]
        for page, order in (("samples_edit_beetle", beetle), ("samples_add_beetle", beetle),
                            ("samples_identify", ["scientificName", "identifiedBy", "dateIdentified", "not-sure", "identificationRemarks"])):
            html = self.form(page, sample).content.decode()
            self.assertEqual(re.findall(r'data-(?:field|testid)="(scientificName|individualCount|sex|identifiedBy|dateIdentified|identificationRemarks|not-sure)"',
                                        html)[:5], order, page)
        html = self.page(self.editor, reverse("samples_add_vial")).content.decode()
        self.assertLess(html.index('data-field="sex"'), html.index('data-testid="not-sure"'))
        for page in ("samples_edit_vial", "samples_move", "samples_remove"):
            self.assertNotContains(self.form(page, sample), 'data-testid="not-sure"')


class OffersTests(EditPageCase):
    """What the page offers for a name that is not in our list."""

    def test_a_name_that_is_written_short(self):
        make_species("Fictus minor", scientific_name_authority="Nobody, 1900")
        sample = make_sample(vial=1)
        for said in ("F. minor", "Fict. minor", "Fictus mino", "F. min"):
            self.open("samples_identify", sample)
            self.send(scientificName=said, identifiedBy="Doe, Jane")
            self.assertEqual((self.problems(), self.offers("scientificName")),
                             ({"scientificName": "This name is not in our species list."}, ["Fictus minor Nobody, 1900"]), said)

    def test_not_more_than_three_and_what_most_samples_are_first(self):
        for n in range(5):
            make_species(f"Fictus number{chr(97 + n)}")
        make_sample(species="Fictus numbere")
        self.assertEqual(names.meant_by("F. number"), ["Fictus numbere", "Fictus numbera", "Fictus numberb"])
