"""The tab "Compare": the beetles that are something else at the lab than in the gallery."""
import re
from unittest import mock

from django.db import connection
from django.test.utils import CaptureQueriesContext

from beetlesgallery.beetles_app.areas import BROWSE_IMAGES, SAMPLES_BROWSE, SAMPLES_PRIVATE
from beetlesgallery.beetles_app.models import AreaGrant
from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_beetle, make_image

from . import links
from .links import samples_with
from .models import Vial
from .test_links import words
from .testing import make_sample, make_species, person


class ComparePageTests(PageBehaviourCase):
    url = "/samples/compare/"

    def setUp(self):
        super().setUp()
        self.reader, self.insider = person("reader", SAMPLES_BROWSE), person("insider", SAMPLES_PRIVATE)
        self.minor, self.unus = make_species("Fictus minor"), make_species("Alius unus")

    def page(self, user, view="different", **more):
        self.client.force_login(user)
        response = self.client.get(self.url, {"show": view, **more})
        self.assertEqual(response.status_code, 200)
        return response

    def rows(self, user, view="different", **more):
        """The table, as a person reads it: a list of (sample, in the gallery, at the lab, images)."""
        table = re.search(r'data-testid="compare-list">(.*?)</table>', self.page(user, view, **more).content.decode(), re.S)
        return [tuple(words(cell) for cell in re.findall(r"<td.*?</td>", row, re.S))
                for row in re.findall(r"<tr.*?</tr>", table[1], re.S)[1:]] if table else []

    def all_rows(self, user):
        """{view: its rows}, after a check that the numbers on the three tabs are the numbers of rows."""
        rows = {view: self.rows(user, view) for view in ("different", "lab", "here")}
        self.assertEqual([number for _view, _label, number in self.page(user).context["views"]], [len(found) for found in rows.values()])
        return {view: found for view, found in rows.items() if found}

    def vial(self, number, entry, *names, **fields):
        """An image of our species `entry` from this vial, with a sample in the vial for each of these species."""
        for name in names:
            make_sample(vial=number, species=name, **fields)
            fields = {}   # what is about the whole vial is said once
        return make_beetle(taxon=entry, depicts_specimen=f"Vial_{number}")

    def test_who_may_open_it(self):
        self.assertRedirectsToLogin(self.client.get(self.url))
        for user in (self.user, self.staff):
            self.client.force_login(user)
            self.assertEqual(self.client.get(self.url).status_code, 403)
        for user in (self.reader, self.insider, self.superuser):
            self.assertIn("no-store", self.page(user)["Cache-Control"])
            self.assertContains(self.page(user), 'data-testid="compare-none"')

    def test_the_three_lists(self):
        genus = make_species("Fictus sp. undetermined")
        self.vial(1, self.minor, "Alius unus")
        self.vial(2, None, "Fictus minor")
        self.vial(3, genus, "Fictus minor")
        self.vial(4, self.minor, "Fictus sp. undetermined")
        self.vial(5, self.minor, "Alius sp. undetermined")
        self.vial(6, self.minor, None)
        make_beetle(taxon=self.minor, depicts_specimen="UFFE 90077")
        make_sample(id=90077, vial=7, scientificName="Fictus minorr Nobody, 1900")
        make_beetle(taxon=self.minor, depicts_specimen="UFFE 90078")
        make_sample(id=90078, species="Alius unus")
        # The same on both sides, no species on either, and no sample
        self.vial(11, self.minor, "Alius unus", "Fictus minor")
        self.vial(12, make_species("Fictus minor minimus"), "Fictus minor")
        self.vial(13, None, "Fictus sp. undetermined")
        self.vial(14, self.minor)
        make_beetle(taxon=self.minor, depicts_specimen="Another museum 1")
        self.assertEqual(self.all_rows(self.reader), {
            "different": [("Vial 5", "Fictus minor", "Alius sp. undetermined", "1 image"), ("Record 90078", "Fictus minor", "Alius unus", "1 image"),
                          ("Vial 1", "Fictus minor", "Alius unus", "1 image")],
            "lab": [("Vial 2", "Not identified", "Fictus minor", "1 image"), ("Vial 3", "Fictus sp. undetermined", "Fictus minor", "1 image")],
            "here": [("Record 90077", "Fictus minor", "Fictus minorr Nobody, 1900 not in our list", "1 image"),
                     ("Vial 6", "Fictus minor", "Not identified", "1 image"), ("Vial 4", "Fictus minor", "Fictus sp. undetermined", "1 image")],
        })

    def test_where_the_links_go(self):
        make_sample(id=90077, vial=7, species="Alius unus")
        make_sample(id=90078, species="Alius unus")
        for specimen_id in ("Vial_7", "UFFE 90077", "UFFE 90078"):
            make_beetle(taxon=self.minor, depicts_specimen=specimen_id)
        table = re.search(r"<tbody.*</tbody>", self.page(self.reader).content.decode(), re.S)[0]
        self.assertEqual(re.findall(r'href="(/samples/[^"]*)"', table), [
            "/samples/record/90077/", "/samples/vial/7/#sample-images", "/samples/record/90078/", "/samples/record/90078/#sample-images",
            "/samples/vial/7/", "/samples/vial/7/#sample-images"])

    def test_several_images_of_one_specimen_are_one_row(self):
        beetle = self.vial(1, self.minor, "Alius unus")
        make_beetle(image=beetle.image_asset, taxon=self.minor, depicts_specimen="Vial_1")   # a second beetle on the same photo
        make_beetle(taxon=make_species("Tertius novus"), depicts_specimen="vial 001")
        make_beetle(taxon=self.unus, depicts_specimen="Vial_1")
        make_beetle(depicts_specimen="Vial_1")
        self.assertEqual(self.all_rows(self.reader), {"different": [("Vial 1", "Fictus minor Tertius novus", "Alius unus", "2 images")],
                                                      "lab": [("Vial 1", "Not identified", "Alius unus", "1 image")]})

    def test_who_identified_it_and_when(self):
        self.vial(1, self.minor, "Alius unus", identifiedBy="Doe, Jane", dateIdentified="2019-07-03")
        self.vial(2, self.minor, "Alius unus", dateIdentified="2019-07")
        for name in ("Alius unus", "Alius duo"):
            make_sample(vial=3, species=name, identifiedBy="Roe, Rick")
        self.vial(3, self.minor, "Alius tres")
        self.assertEqual([row[2] for row in self.rows(self.reader)], [
            "Alius unus Alius duo Identified by Roe, Rick Alius tres",
            "Alius unus Identified by Doe, Jane, 3 Jul 2019",
            "Alius unus Identified July 2019",
        ])

    def test_private_samples_are_in_no_list_and_no_number(self):
        for number, entry, name in ((1, self.minor, "Alius unus"), (2, None, "Alius unus"), (3, self.minor, None)):
            self.vial(number, entry, name, public=False)
        self.assertEqual(self.all_rows(self.reader), {})
        self.assertEqual({view: len(found) for view, found in self.all_rows(self.insider).items()}, {"different": 1, "lab": 1, "here": 1})
        self.assertContains(self.page(self.insider), 'data-testid="not-public"')

    def test_only_images_this_person_may_see_and_samples_that_are_still_there(self):
        self.vial(1, self.minor, "Alius unus")
        make_beetle(taxon=self.minor, depicts_specimen="Vial_1", is_deleted=True)
        make_beetle(image=make_image(is_deleted=True), taxon=self.minor, depicts_specimen="Vial_1")
        self.vial(2, self.minor, "Alius unus", gone_since="2026-01-01T00:00:00Z")
        self.assertEqual(self.all_rows(self.reader), {"different": [("Vial 1", "Fictus minor", "Alius unus", "1 image")]})
        AreaGrant.objects.create(user=self.reader, area=BROWSE_IMAGES, allowed=False)
        self.assertEqual(self.all_rows(self.reader), {})

    def test_a_copy_is_loaded_in_between(self):
        """The page is made with several queries. A vial that is not public any more after the first ones is left out."""
        for number in (1, 2):
            self.vial(number, self.minor, "Alius unus")

        def hide_one(numbers, user):
            Vial.objects.filter(number=1).update(public_from=None)
            return samples_with(numbers, user)

        with mock.patch.object(links, "samples_with", hide_one):
            self.assertEqual([row[0] for row in self.rows(self.reader)], ["Vial 2"])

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
