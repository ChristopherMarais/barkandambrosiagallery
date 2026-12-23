"""The sample on the page of an image and the images on the page of a sample, and that neither gives a private sample away."""
import re

from django.db import connection
from django.test import SimpleTestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from beetlesgallery.beetles_app.areas import BROWSE_IMAGES, DETAILS, SAMPLES_BROWSE, SAMPLES_PRIVATE
from beetlesgallery.beetles_app.models import AreaGrant, Beetles, Synonym
from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_beetle, make_image, make_taxon
from beetlesgallery.lab import links
from beetlesgallery.lab.links import RECORD, VIAL, read, spellings
from beetlesgallery.lab.models import Sample
from beetlesgallery.lab.testing import make_name, make_sample, person


class NumberTests(SimpleTestCase):
    def test_the_spellings_that_count(self):
        for written in ("Vial_12", "vial 12", "VIAL:12", "Vial: 12", "vial12", "Vial_0012", "  Vial_12 "):
            self.assertEqual(read(written), (VIAL, 12), written)
        for written in ("UFFE 345", "uffe_345", "Uffe:345", "UFFE345", "UFFE 000345"):
            self.assertEqual(read(written), (RECORD, 345), written)

    def test_the_spellings_that_do_not(self):
        for written in ("Vial_12a", "UFFE", "Vial", "Vial_", "UFFE 12 13", "Vial_12_13", "Vial_12, Vial_13", "Vial  12", "Vial-12",
                        "Vial_0", "Vial_1.2", "my Vial_12", "Vial_1234567890", "Vial_\u0661\u0662", "Vial_12\n", "USNMENT 01234567", "12",
                        "UFFE Vial_12", "", " ", None):
            self.assertIsNone(read(written), written)

    def test_what_is_looked_for_is_what_counts(self):
        """The database gets a list of spellings, in lower case. Each has to read as the number, and none may be missing."""
        for kind, number in ((VIAL, 12), (RECORD, 345), (VIAL, 999999999)):
            for written in spellings(kind, number):
                self.assertEqual(read(written), (kind, number), written)
        for written in ("Vial_12", "vial 12", "VIAL:12", "Vial: 12", "vial12", "Vial_0012", "  Vial_12 ", "Vial 000000012"):
            self.assertIn(written.strip(" ").lower(), spellings(VIAL, 12))


class LinksCase(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        self.reader, self.insider = person("reader", SAMPLES_BROWSE), person("insider", SAMPLES_PRIVATE)

    def page(self, user, url):
        self.client.logout()
        if user:
            self.client.force_login(user)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200, (user, url))
        return response

    def specimen(self, user, image):
        return self.page(user, reverse("beetle_detail", args=[image.id])).content.decode()

    def redirected(self, image):
        """Where a visitor ends up who opens the page of an image."""
        self.client.logout()
        response = self.client.get(reverse("beetle_detail", args=[image.id]))
        self.assertRedirectsToLogin(response)
        return response.content

    def block(self, user, image):
        """The words of the block "Sample" on the page of an image, or None when there is no such block."""
        found = re.search(r'data-testid="lab-sample">(.*?)</dl>', self.specimen(user, image), re.S)
        return found and " ".join(re.sub(r"<[^>]*>", " ", found[1]).split())


def without_tokens(page):
    """A page without what is different every time it is opened."""
    return re.sub(r'(csrf-token" content|csrfmiddlewaretoken" value)="\w+"', "", page)


class SampleOfAnImageTests(LinksCase):
    def setUp(self):
        super().setUp()
        self.taxon = make_taxon(scientific_name="Fictus minor", genus="Fictus", species="minor")
        self.name = make_name("Fictus minor Nobody, 1900", taxonRank="species")
        self.image = make_beetle(taxon=self.taxon, depicts_specimen="Vial_12")
        self.said = dict(uffeVialID=12, taxonID=self.name.taxonID, country="Freedonia", locality="Old Mill", eventDate="2019-06-00",
                         recordedBy="Doe, Jane", associatedTaxa="Quercus alba")

    def test_who_sees_the_sample(self):
        make_sample(uffeID=1, uffeLabNotes="zebrawood", **self.said)
        self.assertEqual(self.redirected(self.image), b"")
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
        before = [without_tokens(self.specimen(user, self.image)) for user in people]
        make_sample(uffeIsPublic=0, **self.said)
        make_sample(uffeDaysUntilPublic=90, dateEntered="2999-01-01", **self.said)
        self.assertEqual([without_tokens(self.specimen(user, self.image)) for user in people], before)
        self.assertIn("Vial 12 Not public Species", self.block(self.insider, self.image))
        make_sample(**self.said)
        self.assertNotIn("Not public", self.block(self.reader, self.image))
        self.assertNotIn("Also in this vial", self.block(self.reader, self.image))

    def test_nothing_is_asked_for_somebody_without_the_switch(self):
        make_sample(**self.said)
        other = make_beetle(taxon=self.taxon, depicts_specimen="Another museum 12")
        asked = {}
        for user in (self.user, self.staff, self.reader):
            for image in (self.image, other):
                self.specimen(user, image)   # what is kept between two pages is there now
                with CaptureQueriesContext(connection) as queries:
                    self.specimen(user, image)
                asked[user, image] = [query["sql"] for query in queries if "lab_" in query["sql"]]
        self.assertEqual({key: len(queries) for key, queries in asked.items() if queries}, {(self.reader, self.image): 2})

    def test_no_cache_on_the_way_may_keep_the_page(self):
        """Cloudflare is in front of the site, and the page has the same address for everybody."""
        url = reverse("beetle_detail", args=[self.image.id])
        for user in (self.reader, self.insider, self.superuser):
            kept = self.page(user, url)["Cache-Control"]
            self.assertIn("no-store", kept)
            self.assertIn("private", kept)

    def test_an_image_without_a_sample_says_nothing_about_samples(self):
        gone = make_sample(uffeID=7, uffeVialID=70)
        Sample.objects.filter(pk=gone.pk).update(gone_since="2026-01-01T00:00:00Z")
        for specimen_id in ("Vial_13", "UFFE 13", "Vial_70", "UFFE 7", "Vial_12a", "Another museum 12", "", None):
            image = make_beetle(depicts_specimen=specimen_id)
            self.assertNotIn("lab-sample", self.specimen(self.insider, image), specimen_id)

    def test_a_record_number_is_one_sample(self):
        make_sample(uffeID=344, **self.said)
        make_sample(uffeID=345, uffeVialID=12, scientificName="Alius unus")
        image = make_beetle(depicts_specimen="UFFE 000345")
        self.assertEqual(self.block(self.reader, image), "Sample Record 345 Species Alius unus")
        self.assertIn('href="/samples/record/345/"', self.specimen(self.reader, image))

    def test_the_beetle_of_the_image_comes_first(self):
        make_sample(uffeID=1, uffeVialID=12, scientificName="Alius unus", locality="Elsewhere")
        make_sample(uffeID=2, uffeVialID=12, scientificName="Alius unus")
        make_sample(uffeID=3, uffeVialID=12, scientificName="Fictus sp_4", taxonID=make_name("Fictus sp_4", taxonRank="morphospecies").taxonID)
        make_sample(uffeID=4, **self.said)
        make_sample(uffeID=5, uffeVialID=12, scientificName="Secretus occultus", uffeIsPublic=0)
        block = self.block(self.reader, self.image)
        self.assertIn("Vial 12 Species Fictus minor Nobody, 1900 Place Old Mill, Freedonia", block)
        self.assertTrue(block.endswith("Also in this vial Alius unus ; Fictus sp_4"), block)
        self.assertNotIn("The lab has", block)
        self.assertIn("Secretus occultus", self.block(self.insider, self.image))


class OtherSpeciesTests(LinksCase):
    """The line "The lab has ..., not ..." on the page of an image."""
    def setUp(self):
        super().setUp()
        self.taxon = make_taxon(scientific_name="Fictus minor", genus="Fictus", species="minor", tribe="Fictini")
        self.other = make_taxon(scientific_name="Alius unus", genus="Alius", species="unus", tribe="Fictini")
        Synonym.objects.create(taxon=self.taxon, name_id="s1", described_scientific_name="Vetus minor")
        self.image = make_beetle(taxon=self.taxon, depicts_specimen="Vial_12")

    def lab_has(self, *names, user=None, image=None):
        for name, rank in names:
            make_sample(uffeVialID=12, taxonID=make_name(name, taxonRank=rank).taxonID)
        found = re.search(r'data-testid="lab-has">(.*?)</p>', self.specimen(user or self.reader, image or self.image))
        Sample.objects.all().delete()
        return found and re.sub(r"<[^>]*>", "", found[1])

    def test_another_species(self):
        self.assertEqual(self.lab_has(("Alius unus Nobody, 1900", "species")), "The lab has Alius unus, not Fictus minor.")
        self.assertEqual(self.lab_has(("Alius unus", "species"), ("Tertius novus", "species"), ("Quartus ultimus", "species")),
                         "The lab has Alius unus, Tertius novus and Quartus ultimus, not Fictus minor.")

    def test_the_same_species_by_any_name_or_only_a_group(self):
        for names in ([("Fictus minor", "species")], [("Vetus minor", "species")], [("Alius unus", "species"), ("Vetus minor", "species")],
                      [("Fictus", "genus")], [("Fictus sp_1", "morphospecies")], [("Coleoptera", "order")]):
            self.assertIsNone(self.lab_has(*names), names)

    def test_an_image_without_a_species(self):
        group = make_taxon(scientific_name="Fictus sp. undetermined", genus="Fictus", species="sp. undetermined")
        for taxon in (None, group):
            image = make_beetle(taxon=taxon, depicts_specimen="Vial_12")
            self.assertIsNone(self.lab_has(("Alius unus", "species"), image=image))

    def test_a_private_sample_is_not_in_the_line(self):
        make_sample(uffeVialID=12, scientificName="Secretus occultus", uffeIsPublic=0)
        self.assertEqual(self.lab_has(("Alius unus", "species")), "The lab has Alius unus, not Fictus minor.")


class ImagesOfASampleTests(LinksCase):
    def setUp(self):
        super().setUp()
        self.taxon = make_taxon(scientific_name="Fictus minor")
        make_sample(uffeID=1, uffeVialID=12)
        make_sample(uffeID=2, uffeVialID=12, uffeIsPublic=0)

    def images(self, user, url="/samples/vial/12/"):
        """The images on the page of a sample, as (address, the name under it)."""
        page = self.page(user, url).content.decode()
        section = re.search(r'data-testid="sample-images">(.*?)</section>', page, re.S)
        found = re.findall(r'<a href="/beetles/([\w-]+)/".*?<span class="mt-1[^>]*>(.*?)</span>', section[1] if section else "", re.S)
        return {(address, re.sub("<[^>]*>", "", name)) for address, name in found}

    def test_of_the_vial_and_of_the_records_in_it(self):
        in_vial = make_beetle(taxon=self.taxon, depicts_specimen="Vial_12")
        zeros, record = make_beetle(depicts_specimen="vial 0012"), make_beetle(depicts_specimen="UFFE 1")
        for other in ("Vial_123", "Vial_1", "UFFE 12", "UFFE 3", "12"):
            make_beetle(depicts_specimen=other)
        expected = {(str(in_vial.id), "Fictus minor"), (str(zeros.id), "Unidentified"), (str(record.id), "Unidentified")}
        self.assertEqual(self.images(self.reader), expected)
        self.assertEqual(self.images(self.insider), expected)

    def test_an_image_of_a_private_record_does_not_give_it_away(self):
        secret = make_beetle(depicts_specimen="UFFE 2")
        self.assertEqual(self.images(self.reader), set())
        self.assertEqual(self.images(self.insider), {(str(secret.id), "Unidentified")})

    def test_a_record_without_a_vial(self):
        make_sample(uffeID=5)
        image = make_beetle(depicts_specimen="UFFE 5")
        make_beetle(depicts_specimen="Vial_5")
        self.assertEqual(self.images(self.reader, "/samples/record/5/"), {(str(image.id), "Unidentified")})

    def test_only_images_this_person_may_see(self):
        make_beetle(depicts_specimen="Vial_12", is_deleted=True)
        make_beetle(image=make_image(is_deleted=True), depicts_specimen="Vial_12")
        self.assertNotIn("sample-images", self.page(self.insider, "/samples/vial/12/").content.decode())
        make_beetle(depicts_specimen="Vial_12")
        self.assertEqual(len(self.images(self.reader)), 1)
        for key in (BROWSE_IMAGES, DETAILS):
            user = person(f"without {key}", SAMPLES_BROWSE)
            AreaGrant.objects.create(user=user, area=key, allowed=False)
            self.assertEqual(self.images(user), set())

    def test_two_beetles_on_one_photo_are_one_picture(self):
        photo = make_image()
        for _ in range(2):
            make_beetle(image=photo, depicts_specimen="Vial_12")
        self.assertEqual(len(self.images(self.reader)), 1)

    def test_the_rest_is_a_search_in_the_image_browser(self):
        for _ in range(24):
            make_beetle(depicts_specimen="Vial_12")
        self.assertNotIn("more-images", self.page(self.reader, "/samples/vial/12/").content.decode())
        make_beetle(depicts_specimen="vial 012")
        make_beetle(depicts_specimen="UFFE 1")
        make_beetle(depicts_specimen="Another museum 12")
        page = self.page(self.reader, "/samples/vial/12/").content.decode()
        self.assertEqual(len(self.images(self.reader)), 24)
        address, text = re.search(r'<a href="([^"]*)"[^>]*data-testid="more-images">(.*?)</a>', page).groups()
        self.assertEqual(re.sub("<[^>]*>", "", text), "and 2 more")
        found = self.client.get(address, headers={"X-Requested-With": "XMLHttpRequest"})   # the page asks for its images itself
        self.assertEqual(found.context["total_matches"], 26)

    def test_the_index_is_used(self):
        """It only is when the query writes the specimen ID the way the index does."""
        images = Beetles.objects.annotate(specimen=links.SPECIMEN).filter(specimen__in=spellings(VIAL, 12))
        with connection.cursor() as cursor:
            cursor.execute("SET LOCAL enable_seqscan = off")   # a few rows are quicker to read without an index
        self.assertIn("beetles_lower_specimen_idx", images.explain())
