"""Samples and their images: on the page of an image, on the page of a vial and in the list, and that none gives a private sample away."""
import re

from django.db import connection
from django.test import SimpleTestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils.html import strip_tags

from beetlesgallery.beetles_app.areas import BROWSE_IMAGES, DETAILS, SAMPLES_BROWSE, SAMPLES_EDIT, SAMPLES_PRIVATE
from beetlesgallery.beetles_app.models import AreaGrant, Beetles, Taxon
from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_beetle, make_image

from . import links
from .links import DIFFERENT, ONLY_HERE, ONLY_LAB, RECORD, VIAL
from .models import Sample
from .testing import make_sample, make_species, person

LAB_IDS = {"Vial_12": (VIAL, 12), "vial 12": (VIAL, 12), "VIAL:12": (VIAL, 12), "Vial: 12": (VIAL, 12), "vial12": (VIAL, 12), "Vial_0012": (VIAL, 12),
           "  Vial_12 ": (VIAL, 12), "UFFE 345": (RECORD, 345), "uffe_345": (RECORD, 345), "Uffe:345": (RECORD, 345), "UFFE345": (RECORD, 345),
           "UFFE 000345": (RECORD, 345), "Vial_999999999": (VIAL, 999999999)}
OTHER_IDS = ("Vial_12a", "UFFE", "Vial", "Vial_", "UFFE 12 13", "Vial_12_13", "Vial_12, Vial_13", "Vial  12", "Vial-12", "Vial_0", "Vial_1.2",
             "my Vial_12", "Vial_1234567890", "Vial_\u0661\u0662", "Vial_12\n", "USNMENT 01234567", "12", "UFFE Vial_12", "", " ", None)


def words(html):
    return " ".join(strip_tags(html.replace("<", " <")).split())


class NumberTests(SimpleTestCase):
    def test_only_a_whole_match_counts(self):
        for written, number in LAB_IDS.items():
            self.assertEqual(links.read(written), number, written)
        for written in OTHER_IDS:
            self.assertIsNone(links.read(written), written)

    def test_the_spellings_that_are_looked_for_are_the_ones_that_count(self):
        """The database gets them in lower case. Each has to read as the number, and none may be missing."""
        for number in set(LAB_IDS.values()):
            for written in links.spellings([number]):
                self.assertEqual(links.read(written), number, written)
        for written, number in LAB_IDS.items():
            self.assertIn(written.strip(" ").lower(), links.spellings([number]))


class CompareTests(SimpleTestCase):
    """The rules, by the entries of our list on both sides. None is no entry: no name, or one that is not in our list."""
    minor, small, unus = (Taxon(scientific_name=name, genus=name.split()[0], tribe="Fictini", subfamily="Fictinae")
                          for name in ("Fictus minor", "Fictus minor minimus", "Alius unus"))
    genus, tribe, far = (Taxon(scientific_name=f"{name} sp. undetermined") for name in ("Fictus", "Fictini", "Remotini"))

    def compare(self, here, *cases):
        for expected, *at_lab in cases:
            self.assertEqual(links.compare(here, at_lab), expected, at_lab)

    def test_a_species_here(self):
        self.compare(self.minor, (None, self.minor), (None, self.small), (DIFFERENT, self.unus), (ONLY_HERE, None), (ONLY_HERE, self.genus),
                     (ONLY_HERE, self.tribe), (DIFFERENT, self.far), (DIFFERENT, self.unus, self.far))

    def test_a_vial_with_several(self):
        """It agrees when one of them has our species. As long as one of them can be the beetle of the image, it is not different."""
        self.compare(self.minor, (None, self.unus, None, self.minor), (ONLY_HERE, self.unus, None), (ONLY_HERE, self.unus, self.genus))

    def test_no_species_here(self):
        self.compare(None, (ONLY_LAB, self.minor), (ONLY_LAB, self.genus, self.minor), (None, None), (None, self.genus))
        self.compare(self.genus, (ONLY_LAB, self.minor), (ONLY_LAB, self.unus), (None, None), (None, self.far), (None, self.unus, self.genus))


class LinksCase(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        self.reader, self.insider = person("reader", SAMPLES_BROWSE), person("insider", SAMPLES_PRIVATE)
        self.minor = make_species("Fictus minor", scientific_name_authority="Nobody, 1900")

    def page(self, user, url, **query):
        self.client.force_login(user)
        response = self.client.get(url, query)
        self.assertEqual(response.status_code, 200, (user, url))
        return response

    def specimen(self, user, image):
        return self.page(user, reverse("beetle_detail", args=[image.id])).content.decode()

    def block(self, user, image):
        """The words of the block "Sample" on the page of an image, or None when there is no such block."""
        found = re.search(r'data-testid="lab-sample">(.*?)</dl>', self.specimen(user, image), re.S)
        return found and words(found[1])

    def without(self, key):
        """Somebody who may browse samples, but not everything about images."""
        user = person(f"without {key}", SAMPLES_BROWSE)
        AreaGrant.objects.create(user=user, area=key, allowed=False)
        return user


def without_tokens(page):
    """A page without what is different every time it is opened."""
    return re.sub(r'(csrf-token" content|csrfmiddlewaretoken" value)="\w+"', "", page)


class SampleOfAnImageTests(LinksCase):
    def setUp(self):
        super().setUp()
        self.image = make_beetle(taxon=self.minor, depicts_specimen="Vial_12")
        self.said = dict(vial=12, species="Fictus minor", country="Freedonia", locality="Old Mill", eventDate="2019-06",
                         recordedBy="Doe, Jane", associatedTaxa="Quercus alba")

    def test_who_sees_the_sample(self):
        make_sample(id=1, labNotes="zebrawood", **self.said)
        self.client.logout()
        response = self.client.get(reverse("beetle_detail", args=[self.image.id]))
        self.assertRedirectsToLogin(response)
        self.assertEqual(response.content, b"")
        for user in (self.user, self.staff):
            self.assertIsNone(self.block(user, self.image))
            for word in ("Old Mill", "Doe, Jane", "Quercus", "/samples/", "lab-sample"):
                self.assertNotIn(word, self.specimen(user, self.image))
        for user in (self.reader, self.insider, self.superuser):
            self.assertEqual(self.block(user, self.image),
                             "Sample Vial 12 Species Fictus minor Nobody, 1900 Place Old Mill, Freedonia Collected June 2019 "
                             "Collected by Doe, Jane Host or other species Quercus alba")
            self.assertIn('href="/samples/vial/12/"', self.specimen(user, self.image))
            self.assertNotIn("zebrawood", self.specimen(user, self.image))

    def test_a_private_sample_leaves_no_trace(self):
        """For whoever may not see it the page is the same, letter for letter, as when there is no such sample."""
        people = (self.user, self.staff, self.reader)
        record = make_beetle(taxon=self.minor, depicts_specimen="UFFE 1")
        before = [without_tokens(self.specimen(user, image)) for user in people for image in (self.image, record)]
        make_sample(id=1, public=False, **self.said)
        make_sample(id=2, vial=12, species="Fictus minor")   # goes into the same vial, which stays private
        self.assertEqual([without_tokens(self.specimen(user, image)) for user in people for image in (self.image, record)], before)
        self.assertIn("Vial 12 Not public Species", self.block(self.insider, self.image))
        self.assertIn("Record 1, in vial 12 Not public Species", self.block(self.insider, record))

    def test_nothing_is_asked_for_somebody_without_the_switch(self):
        make_sample(**self.said)
        other = make_beetle(taxon=self.minor, depicts_specimen="Another museum 12")
        asked = {}
        for user in (self.user, self.staff, self.reader):
            for image in (self.image, other):
                self.specimen(user, image)   # what is kept between two pages is there now
                with CaptureQueriesContext(connection) as queries:
                    self.specimen(user, image)
                asked[user, image] = [query["sql"] for query in queries if "lab_" in query["sql"]]
        self.assertEqual({key: len(queries) for key, queries in asked.items() if queries}, {(self.reader, self.image): 1})

    def test_no_cache_on_the_way_may_keep_the_page(self):
        """Cloudflare is in front of the site, and the page has the same address for everybody."""
        url = reverse("beetle_detail", args=[self.image.id])
        for user in (self.reader, self.insider, self.superuser):
            kept = self.page(user, url)["Cache-Control"]
            self.assertIn("no-store", kept)
            self.assertIn("private", kept)

    def test_an_image_without_a_sample_says_nothing_about_samples(self):
        make_sample(id=7, vial=70, gone_since="2026-01-01T00:00:00Z")
        for specimen_id in ("Vial_13", "UFFE 13", "Vial_70", "UFFE 7", "Vial_12a", "Another museum 12", "", None):
            image = make_beetle(depicts_specimen=specimen_id)
            self.assertNotIn("lab-sample", self.specimen(self.insider, image), specimen_id)

    def test_a_record_number_is_one_sample(self):
        make_sample(id=344, **self.said)
        make_sample(id=345, vial=12, scientificName="Alius unus")
        make_sample(id=346)
        image, unidentified = make_beetle(depicts_specimen="UFFE 000345"), make_beetle(depicts_specimen="UFFE 346")
        self.assertIn("Sample Record 345, in vial 12 Species Alius unus not in our list Place Old Mill", self.block(self.reader, image))
        self.assertIn('href="/samples/record/345/"', self.specimen(self.reader, image))
        self.assertEqual(self.block(self.reader, unidentified), "Sample Record 346 Species Not identified")

    def test_the_beetle_of_the_image_comes_first(self):
        make_sample(id=1, vial=12, species="Alius unus")
        make_sample(id=2, vial=12, species="Alius unus")
        make_sample(id=3, vial=12, scientificName="Fictus sp_4")
        make_sample(id=4, vial=12)
        make_sample(id=5, vial=12, species="Fictus minor")
        block = self.block(self.reader, self.image)
        self.assertEqual(block, "Sample Vial 12 Species Fictus minor Nobody, 1900 "
                                "Also in this vial Alius unus ; Fictus sp_4 not in our list ; Not identified")

    def lab_has(self, *names):
        """The line "The lab has ..., not ..." when the vial of the image has these."""
        for name in names:
            make_sample(vial=12, species=name)
        found = re.search(r'data-testid="lab-has">(.*?)</p>', self.specimen(self.reader, self.image))
        Sample.objects.all().delete()
        return found and strip_tags(found[1])

    def test_the_lab_has_something_else(self):
        self.assertEqual(self.lab_has("Alius unus"), "The lab has Alius unus, not Fictus minor.")
        self.assertEqual(self.lab_has("Alius unus", "Tertius novus", "Alius unus", "Remotus sp. undetermined"),
                         "The lab has Alius unus, Tertius novus and Remotus sp. undetermined, not Fictus minor.")
        for names in (["Fictus minor"], ["Alius unus", "Fictus minor"], ["Fictus sp. undetermined"], [None]):
            self.assertIsNone(self.lab_has(*names), names)


class ImagesOfASampleTests(LinksCase):
    """On the page of a vial or a record."""
    def setUp(self):
        super().setUp()
        make_sample(id=1, vial=12)

    def images(self, user, url="/samples/vial/12/", **query):
        """The images on the page, as (address, the name under it)."""
        section = re.search(r'data-testid="sample-images">(.*?)</section>', self.page(user, url, **query).content.decode(), re.S)
        found = re.findall(r'<a href="/beetles/([\w-]+)/".*?<span class="mt-1[^>]*>(.*?)</span>', section[1] if section else "", re.S)
        return {(address, strip_tags(name)) for address, name in found}

    def test_of_the_vial_and_of_the_records_in_it(self):
        in_vial = make_beetle(taxon=self.minor, depicts_specimen="Vial_12")
        zeros, record = make_beetle(depicts_specimen="vial 0012"), make_beetle(depicts_specimen="UFFE 1")
        for other in ("Vial_123", "Vial_1", "UFFE 12", "UFFE 3", "12"):
            make_beetle(depicts_specimen=other)
        expected = {(str(in_vial.id), "Fictus minor"), (str(zeros.id), "Unidentified"), (str(record.id), "Unidentified")}
        for user in (self.reader, self.insider):
            self.assertEqual(self.images(user), expected)

    def test_a_record_without_a_vial(self):
        make_sample(id=5)
        image = make_beetle(depicts_specimen="UFFE 5")
        make_beetle(depicts_specimen="Vial_5")
        self.assertEqual(self.images(self.reader, "/samples/record/5/"), {(str(image.id), "Unidentified")})

    def test_an_image_of_another_species(self):
        """It says so under it: somebody typed a wrong number, or one of the two names is wrong."""
        duo, group = make_species("Fictus duo"), make_species("Fictus sp. undetermined")
        make_sample(id=2, vial=12, species="Fictus minor")
        make_sample(id=3, vial=12, species="Alius unus", gone_since="2026-01-01T00:00:00Z")   # not in it any more
        make_sample(id=4, vial=13, species="Fictus minor")
        make_sample(id=5, vial=13, species="Alius unus")
        make_sample(id=6, species="Fictus sp. undetermined")
        unus = Taxon.objects.get(scientific_name="Alius unus")

        def said(user, vial=None, record=None, **image):
            image = make_beetle(**image)
            page = self.page(user, f"/samples/vial/{vial}/" if vial else f"/samples/record/{record}/").content.decode()
            its = page.split(f'<a href="/beetles/{image.id}/"')[1].split("</a>")[0]
            image.delete()
            return "The lab has another species" in its

        for user in (self.reader, self.insider):
            for taxon, specimen_id, where, is_another in (
                    (duo, "Vial_12", {"vial": 12}, False),            # nobody has said what record 1 is
                    (duo, "UFFE 2", {"vial": 12}, True),              # but this one is a Fictus minor
                    (self.minor, "UFFE 2", {"vial": 12}, False), (duo, "Vial_13", {"vial": 13}, True), (unus, "Vial_13", {"vial": 13}, False),
                    (unus, "UFFE 4", {"vial": 13}, True),             # that is the other one in the vial
                    (None, "Vial_13", {"vial": 13}, False), (group, "Vial_13", {"vial": 13}, False),
                    (duo, "UFFE 6", {"record": 6}, False), (unus, "UFFE 6", {"record": 6}, True)):
                self.assertEqual(said(user, taxon=taxon, depicts_specimen=specimen_id, **where), is_another, (user, taxon, specimen_id))
        self.assertFalse(said(person("editor", SAMPLES_EDIT), taxon=duo, depicts_specimen="UFFE 3", vial=12))   # they see what was removed

    def test_only_images_this_person_may_see(self):
        make_beetle(depicts_specimen="Vial_12", is_deleted=True)
        make_beetle(image=make_image(is_deleted=True), depicts_specimen="Vial_12")
        self.assertNotContains(self.page(self.insider, "/samples/vial/12/"), "sample-images")
        make_beetle(depicts_specimen="Vial_12")
        self.assertEqual(len(self.images(self.reader)), 1)
        for key in (BROWSE_IMAGES, DETAILS):
            self.assertEqual(self.images(self.without(key)), set())

    def test_two_beetles_on_one_photo_are_one_picture(self):
        photo = make_image()
        for _ in range(2):
            make_beetle(image=photo, depicts_specimen="Vial_12")
        self.assertEqual(len(self.images(self.reader)), 1)

    def test_twenty_four_and_the_rest_when_asked(self):
        for _ in range(24):
            make_beetle(depicts_specimen="Vial_12")
        self.assertNotContains(self.page(self.reader, "/samples/vial/12/"), "more-images")
        make_beetle(depicts_specimen="vial 012")
        make_beetle(depicts_specimen="UFFE 1")
        self.assertEqual(len(self.images(self.reader)), 24)
        page = self.page(self.reader, "/samples/vial/12/").content.decode()
        self.assertEqual(words(re.search(r'<a href="\?images=all#sample-images"[^>]*>.*?</a>', page)[0]), "and 2 more")
        self.assertEqual(len(self.images(self.reader, images="all")), 26)
        self.assertNotContains(self.page(self.reader, "/samples/vial/12/", images="all"), "more-images")

    def test_the_index_is_used(self):
        """It only is when the query writes the specimen ID the way the index does."""
        images = Beetles.objects.annotate(specimen=links.SPECIMEN).filter(specimen__in=links.spellings([(VIAL, 12)]))
        with connection.cursor() as cursor:
            cursor.execute("SET LOCAL enable_seqscan = off")   # a few rows are quicker to read without an index
        self.assertIn("beetles_lower_specimen_idx", images.explain())


class ImagesInTheListTests(LinksCase):
    """The sign with the number of images, and the filter "With images here"."""
    url = "/samples/"

    def setUp(self):
        super().setUp()
        make_sample(id=1, vial=12)
        make_sample(id=2, vial=12)
        make_sample(id=3, vial=13)
        make_sample(id=4)
        make_sample(id=5)
        make_sample(id=6, vial=60, public=False)
        photo = make_image()
        for specimen_id in ("Vial_12", "vial 0012", "UFFE 2", "UFFE 4", "UFFE 6", "Vial_60", "Vial_120", "Another museum 13"):
            make_beetle(image=photo if "12" in specimen_id else None, depicts_specimen=specimen_id)   # two are on one photo

    def found(self, user, **query):
        return [line["sample"].pk for line in self.page(user, self.url, **query).context.get("lines", [])]

    def signs(self, user, **query):
        """{record number: (where the sign goes, the number on it)}."""
        page = self.page(user, self.url, **query).content.decode()
        rows = re.findall(r'<tr[^>]*data-record="(\d+)">(.*?)</tr>', page, re.S)
        signs = {int(record): re.search(r'<a href="([^"]*)"[^>]*data-testid="images">(.*?)</a>', row, re.S) for record, row in rows}
        return {record: (sign[1], words(sign[2])) for record, sign in signs.items() if sign}

    def test_the_sign(self):
        expected = {1: ("/samples/vial/12/#sample-images", "1"), 2: ("/samples/vial/12/#sample-images", "2"),
                    4: ("/samples/record/4/#sample-images", "1")}
        self.assertEqual(self.signs(self.reader), expected)
        self.assertEqual(self.signs(self.insider), expected | {6: ("/samples/vial/60/#sample-images", "2")})

    def test_the_filter(self):
        self.assertEqual((self.found(self.reader, images="yes"), self.found(self.reader, images="no")), ([2, 1, 4], [3, 5]))
        self.assertEqual((self.found(self.insider, images="yes"), self.found(self.insider, images="no")), ([6, 2, 1, 4], [3, 5]))
        self.assertEqual(self.found(self.reader, images="yes", q="vial 12"), [2, 1])
        response = self.page(self.reader, self.url, images="yes")
        self.assertEqual(response.context["counts"], {"samples": 3, "vials": 1})
        self.assertContains(response, "With images here: <strong>yes</strong>")
        self.assertContains(response, '<option value="yes" selected>')

    def test_only_images_this_person_may_see(self):
        Beetles.objects.filter(depicts_specimen="UFFE 4").update(is_deleted=True)
        self.assertEqual(self.found(self.reader, images="yes"), [2, 1])
        self.assertNotIn(4, self.signs(self.reader))
        for key in (BROWSE_IMAGES, DETAILS):
            user = self.without(key)
            self.assertEqual(self.signs(user), {})
            for asked in ("yes", "no"):   # not even that there is something to ask
                response = self.page(user, self.url, images=asked)
                self.assertEqual(len(response.context["lines"]), 5)
                self.assertNotContains(response, "With images")

    def test_one_query_for_the_signs(self):
        def queries(user):
            self.page(user, self.url)   # what is kept between two pages is there now
            with CaptureQueriesContext(connection) as made:
                self.client.get(self.url)
            return len(made)

        self.assertEqual(queries(self.reader) - queries(self.without(DETAILS)), 1)

    def test_every_spelling_is_found(self):
        Beetles.objects.all().delete()
        for specimen_id in (*LAB_IDS, *OTHER_IDS):
            make_beetle(depicts_specimen=specimen_id)
        found = links.lab_images(self.reader).values_list("depicts_specimen", flat=True)
        self.assertCountEqual(filter(None, map(links.read, found)), LAB_IDS.values())
