"""Which of our species a name of the lab is, and the tab "Names" with the beetles that have another name on the other side."""
import re

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils.html import strip_tags

from beetlesgallery.beetles_app.areas import BROWSE_IMAGES, SAMPLES_BROWSE, SAMPLES_PRIVATE
from beetlesgallery.beetles_app.models import AreaGrant, Synonym
from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_beetle, make_image, make_taxon
from beetlesgallery.lab.models import Person, Sample, Taxon
from beetlesgallery.lab.names import NOT_FOUND, OLDER, OTHERWISE, SAME, OurNames
from beetlesgallery.lab.testing import make_name, make_sample, person


def ours(name, tribe="Fictini", author="Nobody, 1900", older=()):
    """A species in our list, with the names it had before."""
    genus, *epithet = name.split()
    taxon = make_taxon(scientific_name=name, scientific_name_authority=author, genus=genus, species=" ".join(epithet), tribe=tribe,
                       subfamily="Fictinae")
    for old in older:
        Synonym.objects.create(taxon=taxon, name_id=f"{old} of {name}", described_scientific_name=old,
                               described_scientific_name_authority="Nobody, 1900")
    return taxon


class FindTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        ours("Fictus minor", older=["Vetus minor", "Vetus duplex"])
        ours("Alius unus", older=["Vetus duplex"])
        ours("Fictus longicornis")
        ours("Fictus gemellus alter")
        ours("Fictus gemellus gemellus")
        ours("Remotus solus", tribe="Remotini")
        cls.fictus, cls.fictini = ours("Fictus sp. undetermined"), ours("Fictini sp. undetermined")
        cls.names = OurNames()

    def find(self, name, rank="species", **fields):
        return self.names.find(Taxon(scientificName=name, taxonRank=rank, **fields))

    def assertFinds(self, answer, how, *species, confirm=False):
        self.assertEqual((answer.how, [one.name for one in answer.species]), (how, list(species)))
        self.assertEqual((answer.is_species, answer.confirm, answer.group), (True, confirm, None))

    def assertGroup(self, answer, how, *group, is_species=False):
        self.assertEqual((answer.how, tuple(answer.group or ())), (how, group))
        self.assertEqual((answer.is_species, answer.confirm, answer.species), (is_species, False, ()))

    def test_the_same_name(self):
        for name in ("Fictus minor", "FICTUS  minor", "Fictus minor Nobody, 1900", "<i>Fictus minor</i> Nobody",
                     "Fictus (Subfictus) minor (Nobody, 1900)", "Fictus minor minor"):
            self.assertFinds(self.find(name), SAME, "Fictus minor")
        self.assertFinds(self.find("Fictus minor", rank="morphospecies"), SAME, "Fictus minor")
        self.assertFinds(self.find("Fictus minor", acceptedNameUsage="not recorded"), SAME, "Fictus minor")

    def test_a_species_that_has_subspecies(self):
        """Our list has no row for the species itself then."""
        self.assertFinds(self.find("Fictus gemellus Nobody, 1900"), SAME, "Fictus gemellus gemellus")
        self.assertFinds(self.find("Fictus gemellus alter"), SAME, "Fictus gemellus alter")

    def test_an_older_name(self):
        self.assertFinds(self.find("Vetus minor Nobody, 1900"), OLDER, "Fictus minor")
        self.assertFinds(self.find("Novus minor", acceptedNameUsage="Fictus minor Nobody, 1900"), OLDER, "Fictus minor")
        self.assertFinds(self.find("Novus minor", originalNameUsage="Vetus minor"), OLDER, "Fictus minor")

    def test_an_older_name_of_two_species(self):
        self.assertFinds(self.find("Vetus duplex"), OLDER, "Alius unus", "Fictus minor", confirm=True)
        self.assertFinds(self.find("Vetus duplex", acceptedNameUsage="Alius unus"), OLDER, "Alius unus")

    def test_the_lab_says_that_it_is_another_species_of_ours(self):
        self.assertFinds(self.find("Fictus minor", acceptedNameUsage="Alius unus"), SAME, "Fictus minor", "Alius unus", confirm=True)

    def test_written_another_way(self):
        self.assertFinds(self.find("Alius una"), OTHERWISE, "Alius unus", confirm=True)
        self.assertFinds(self.find("Fictus longicorniss"), OTHERWISE, "Fictus longicornis", confirm=True)
        self.assertFinds(self.find("Fictus longicorne", acceptedNameUsage="Novus longicornis"), OTHERWISE, "Fictus longicornis", confirm=True)
        self.assertGroup(self.find("Fictus longicorniss Nobody, 1950"), NOT_FOUND, "genus", "Fictus", self.fictus.pk, is_species=True)

    def test_in_another_genus(self):
        """Only in the same tribe, and not when the years say that it is another species."""
        self.assertFinds(self.find("Alius longicornis (Nobody, 1901)", taxonTribe="Fictini"), OTHERWISE, "Fictus longicornis", confirm=True)
        for name, tribe in (("Alius longicornis", "Remotini"), ("Alius longicornis", None), ("Alius longicornis Nobody, 1950", "Fictini")):
            self.assertEqual(self.find(name, taxonTribe=tribe).how, NOT_FOUND, (name, tribe))

    def test_only_a_group(self):
        genus, tribe = ("genus", "Fictus", self.fictus.pk), ("tribe", "Fictini", self.fictini.pk)
        for name, rank in (("Fictus", "genus"), ("Fictus sp_1", "morphospecies"), ("Fictus sp. 3", None), ("Fictus X27", "species"),
                           ("Fictus cf. minor", "species")):
            self.assertGroup(self.find(name, rank=rank), SAME, *genus)
        self.assertGroup(self.find("Fictini", rank="tribe"), SAME, *tribe)
        self.assertGroup(self.find("Fictinae", rank="subfamily"), SAME, "subfamily", "Fictinae", None)
        self.assertGroup(self.find("Vetus", rank="genus", acceptedNameUsage="Fictus Nobody, 1890"), OLDER, *genus)
        self.assertGroup(self.find("Novus sp_1", rank="morphospecies", taxonGenus="Novus", taxonTribe="Fictini"), NOT_FOUND, *tribe)
        for name in ("Coleoptera", "not recorded", "", None):
            self.assertGroup(self.find(name, rank=None), NOT_FOUND)

    def test_a_species_we_do_not_have(self):
        self.assertGroup(self.find("Fictus absens"), NOT_FOUND, "genus", "Fictus", self.fictus.pk, is_species=True)
        self.assertGroup(self.find("Papilio absens"), NOT_FOUND, is_species=True)

    def test_our_list_is_read_once(self):
        with self.assertNumQueries(2):
            names = OurNames()
            for name in ("Fictus minor", "Vetus minor", "Alius una", "Fictus absens", "Coleoptera"):
                names.find(Taxon(scientificName=name))


class NamesPageTests(PageBehaviourCase):
    url = "/samples/names/"

    def setUp(self):
        super().setUp()
        self.reader, self.insider = person("reader", SAMPLES_BROWSE), person("insider", SAMPLES_PRIVATE)
        self.minor, self.unus = ours("Fictus minor", older=["Vetus minor"]), ours("Alius unus")

    def page(self, user, view="different", **more):
        self.client.force_login(user)
        response = self.client.get(self.url, {"show": view, **more})
        self.assertEqual(response.status_code, 200)
        return response

    def rows(self, user, view="different", **more):
        """The table, as a person reads it: a list of (sample, in the gallery, at the lab, images)."""
        table = re.search(r'data-testid="names-list">(.*?)</table>', self.page(user, view, **more).content.decode(), re.S)
        return [tuple(" ".join(strip_tags(cell.replace("<", " <")).split()) for cell in re.findall(r"<td.*?</td>", row, re.S))
                for row in re.findall(r"<tr.*?</tr>", table[1], re.S)[1:]] if table else []

    def all_rows(self, user):
        """{view: its rows}, after a check that the numbers on the three tabs are the numbers of rows."""
        rows = {view: self.rows(user, view) for view in ("different", "lab", "here")}
        self.assertEqual([number for _view, _label, number in self.page(user).context["views"]], [len(found) for found in rows.values()])
        return {view: found for view, found in rows.items() if found}

    def vial(self, number, taxon, *names, **fields):
        """An image of our species `taxon` from this vial, with a sample in the vial for each name of the lab."""
        beetle = make_beetle(taxon=taxon, depicts_specimen=f"Vial_{number}")
        for name in names:
            name, rank = name if isinstance(name, tuple) else (name, "species")
            make_sample(uffeVialID=number, taxonID=make_name(name, taxonRank=rank).taxonID if name else None, **fields)
        return beetle

    def test_who_may_open_it(self):
        self.assertRedirectsToLogin(self.client.get(self.url))
        for user in (self.user, self.staff):
            self.client.force_login(user)
            self.assertEqual(self.client.get(self.url).status_code, 403)
        for user in (self.reader, self.insider, self.superuser):
            self.assertIn("no-store", self.page(user)["Cache-Control"])
            self.assertContains(self.page(user), 'data-testid="names-none"')

    def test_the_three_lists(self):
        group = ours("Fictus sp. undetermined")
        self.vial(1, self.minor, "Alius unus Nobody, 1900")
        self.vial(2, None, "Fictus minor")
        self.vial(3, group, "Fictus minor")
        self.vial(4, self.minor, ("Fictus", "genus"))
        self.vial(5, self.minor, None)
        make_beetle(taxon=self.minor, depicts_specimen="UFFE 77")
        make_sample(uffeID=77, scientificName="Alius unus")
        # The same on both sides, no species on either, and no sample
        self.vial(6, self.minor, "Fictus minor Nobody, 1900")
        self.vial(7, None, ("Fictus", "genus"))
        self.vial(8, self.minor)
        make_beetle(taxon=self.minor, depicts_specimen="Another museum 1")
        self.assertEqual(self.all_rows(self.reader), {
            "different": [("Record 77", "Fictus minor", "Alius unus", "1 image"), ("Vial 1", "Fictus minor", "Alius unus Nobody, 1900", "1 image")],
            "lab": [("Vial 2", "Unidentified", "Fictus minor", "1 image"), ("Vial 3", "Fictus sp. undetermined", "Fictus minor", "1 image")],
            "here": [("Vial 5", "Fictus minor", "No species", "1 image"), ("Vial 4", "Fictus minor", "Fictus", "1 image")],
        })

    def test_two_names_of_one_species_are_not_different(self):
        self.vial(1, self.minor, "Vetus minor")
        self.vial(2, self.unus, "Alius una")
        for number, usage in enumerate(("acceptedNameUsage", "originalNameUsage"), start=3):   # ours is an older name for the lab, or a newer one
            make_beetle(taxon=self.minor, depicts_specimen=f"Vial_{number}")
            make_sample(uffeVialID=number, taxonID=make_name("Novus minor", taxonRank="species", **{usage: "Fictus minor"}).taxonID)
        self.assertEqual(self.all_rows(self.insider), {})

    def test_a_vial_with_several_species(self):
        ours("Remotus solus", tribe="Remotini")
        self.vial(1, self.minor, "Alius unus", "Fictus minor")
        self.vial(2, self.minor, "Alius unus", "Tertius novus")
        self.vial(3, self.minor, "Alius unus", ("Fictus sp_1", "morphospecies"))   # that one can be it
        self.vial(4, self.minor, "Alius unus", ("Remotus sp_1", "morphospecies"))
        rows = self.all_rows(self.reader)
        self.assertEqual({view: [row[0] for row in found] for view, found in rows.items()}, {"different": ["Vial 4", "Vial 2"], "here": ["Vial 3"]})
        self.assertEqual(rows["different"][1], ("Vial 2", "Fictus minor", "Alius unus Tertius novus (not in the gallery's species list)", "1 image"))

    def test_several_images_of_one_specimen_are_one_row(self):
        beetle = self.vial(1, self.minor, "Alius unus")
        make_beetle(image=beetle.image_asset, taxon=self.minor, depicts_specimen="Vial_1")   # a second beetle on the same photo
        make_beetle(taxon=self.minor, depicts_specimen="vial 001")
        make_beetle(taxon=self.unus, depicts_specimen="Vial_1")
        make_beetle(depicts_specimen="Vial_1")
        self.assertEqual(self.all_rows(self.reader), {"different": [("Vial 1", "Fictus minor", "Alius unus", "2 images")],
                                                      "lab": [("Vial 1", "Unidentified", "Alius unus", "1 image")]})
        page = self.page(self.reader)
        self.assertContains(page, 'href="/samples/vial/1/"')
        address = re.search(r'href="(/beetles/\?q=[^"]*)"', page.content.decode())[1]
        found = self.client.get(address, headers={"X-Requested-With": "XMLHttpRequest"})
        self.assertEqual(found.context["total_matches"], 4)   # every image of this specimen, whatever its name

    def test_who_identified_it_and_when(self):
        Person.objects.create(number=1, userID="jdoe", userFullName="Doe, Jane")
        self.vial(1, self.minor, "Alius unus", identificationByID="jdoe", dateIdentified="2019-07-03")
        self.vial(2, self.minor, "Alius unus", dateIdentified="2019-07-00")
        self.vial(3, self.minor, "Alius unus", "Alius duo", identifiedBy="Roe, Rick")
        make_sample(uffeVialID=3, scientificName="Alius tres")
        self.assertEqual([row[2] for row in self.rows(self.reader)], [
            "Alius unus Alius duo (not in the gallery's species list) Identified by Roe, Rick Alius tres (not in the gallery's species list)",
            "Alius unus Identified by Doe, Jane, 3 Jul 2019",
            "Alius unus Identified, July 2019",
        ])

    def test_private_samples_are_in_no_list_and_no_number(self):
        for number, taxon, name in ((1, self.minor, "Alius unus"), (2, None, "Alius unus"), (3, self.minor, None)):
            self.vial(number, taxon, name, uffeIsPublic=0)
        self.assertEqual(self.all_rows(self.reader), {})
        self.assertEqual({view: len(found) for view, found in self.all_rows(self.insider).items()}, {"different": 1, "lab": 1, "here": 1})
        self.assertContains(self.page(self.insider), 'data-testid="not-public"')

    def test_a_private_sample_in_a_public_vial_does_not_show_in_the_row(self):
        """Not by its name, and not because the row is gone when it is the private sample that has our species."""
        self.vial(1, self.minor, "Alius unus")
        make_sample(uffeVialID=1, scientificName="Fictus minor", uffeIsPublic=0)
        self.vial(2, self.minor, "Alius unus")
        make_sample(uffeVialID=2, scientificName="Secretus occultus", uffeIsPublic=0)
        self.assertEqual(self.all_rows(self.reader), {"different": [(f"Vial {number}", "Fictus minor", "Alius unus", "1 image") for number in (1, 2)]})
        self.assertNotContains(self.page(self.reader), "not-public")
        self.assertEqual([row[::2] for row in self.rows(self.insider)], [("Vial 2", "Alius unus Secretus occultus (not in the gallery's species list)")])

    def test_only_images_this_person_may_see_and_samples_that_are_still_there(self):
        self.vial(1, self.minor, "Alius unus")
        make_beetle(taxon=self.minor, depicts_specimen="Vial_1", is_deleted=True)
        make_beetle(image=make_image(is_deleted=True), taxon=self.minor, depicts_specimen="Vial_1")
        self.vial(2, self.minor, "Alius unus")
        Sample.objects.filter(uffeVialID=2).update(gone_since="2026-01-01T00:00:00Z")
        self.assertEqual(self.rows(self.reader), [("Vial 1", "Fictus minor", "Alius unus", "1 image")])
        AreaGrant.objects.create(user=self.reader, area=BROWSE_IMAGES, allowed=False)
        self.assertEqual(self.all_rows(self.reader), {})

    def test_fifty_on_a_page_in_the_same_number_of_queries(self):
        self.vial(1, self.minor, "Alius unus")
        self.page(self.reader)   # what is kept between two pages is there now
        with CaptureQueriesContext(connection) as for_one:
            self.client.get(self.url)
        for number in range(2, 52):
            self.vial(number, self.minor, "Alius unus")
        with self.assertNumQueries(len(for_one)):
            self.client.get(self.url)
        self.assertEqual([row[0] for row in self.rows(self.reader)], [f"Vial {number}" for number in range(1, 51)])
        self.assertEqual([row[0] for row in self.rows(self.reader, page=2)], ["Vial 51"])
        self.assertContains(self.page(self.reader), "show=different&amp;page=2")
