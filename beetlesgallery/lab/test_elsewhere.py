"""From the samples to the rest of the website (elsewhere.py, shown.py): the groups, images and other samples of a species, and the tools."""
import html
import re
from urllib.parse import parse_qs, urlsplit

from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from beetlesgallery.beetles_app.areas import AI_IDENTIFY, BROWSE_IMAGES, DETAILS, SAMPLES_BROWSE, SAMPLES_EDIT, TAXONOMY_BROWSE, UPLOAD
from beetlesgallery.beetles_app.models import AreaGrant
from beetlesgallery.beetles_app.testing import make_beetle

from . import editing, elsewhere
from .models import Project
from .test_links import LinksCase, words as spaced
from .testing import make_sample, make_species, person

IMAGES, TAXONOMY = "/beetles/", "/taxonomy/"


def words(page):
    """What somebody reads in it."""
    return html.unescape(spaced(page)).replace(" :", ":")


def leads(page, testid=None):
    """{what a link says: where it goes}, of the links in a page, or in the one paragraph of it with this data-testid."""
    page = page.content.decode()
    if testid:
        found = re.search(rf'<p [^>]*data-testid="{testid}">(.*?)</p>', page, re.S)
        page = found[1] if found else ""
    return {words(said): html.unescape(where) for where, said in re.findall(r'<a [^>]*?href="([^"]*)"[^>]*>(.*?)</a>', page, re.S)}


class ElsewhereCase(LinksCase):
    def vial(self, user, number=12):
        return self.page(user, reverse("samples_vial", args=[number]))

    def about(self, user, number=12):
        """What stands under the name of the only beetle in a vial, and its links."""
        page = self.vial(user, number)
        found = re.search(r'<p [^>]*data-testid="about-species">(.*?)</p>', page.content.decode(), re.S)
        return found and words(found[1]), leads(page, "about-species")

    def list_at(self, user, address):
        """The record numbers in the list of samples at this address."""
        return {line["sample"].pk for line in self.page(user, address).context.get("lines", [])}

    def images_at(self, user, address):
        """How many images the Image browser says it has at this address."""
        path, _, query = address.partition("?")
        page = self.page(user, path, **{name: value for name, [value] in parse_qs(query).items()}, ssr="1")
        return int(re.search(r'data-total-matches="(\d+)"', page.content.decode())[1])


class ValuesOfAVialTests(ElsewhereCase):
    def test_a_value_leads_to_the_samples_with_the_same(self):
        """Each of them is followed: the list has this sample, and not the one where that is different."""
        make_sample(id=1, vial=12, species="Fictus minor", country="Freedonia & Co", stateProvince="North", county="Acorn", locality="Old Mill",
                    recordedBy="Doe, Jane; O'Roe, Rick", associatedCollectors="Quimby, Zed", associatedTaxa="Quercus alba",
                    samplingProtocol="light trap", project="Oaks & pines")
        make_sample(id=2, vial=13, species="Alius unus", country="Sylvania", stateProvince="South", recordedBy="Nobody, Else",
                    associatedTaxa="Pinus", samplingProtocol="by hand", project="Others")
        found = {said: where for said, where in leads(self.vial(self.reader)).items() if where.startswith("/samples/?")}
        self.assertEqual(found.keys(), {"Old Mill", "North", "Freedonia & Co", "Doe, Jane", "O'Roe, Rick", "Quimby, Zed", "Quercus alba", "light trap",
                                        "Oaks & pines"})
        for said, where in found.items():
            self.assertEqual(self.list_at(self.reader, where), {1}, said)
        self.assertEqual(parse_qs(urlsplit(found["North"]).query), {"country": ["Freedonia & Co"], "state": ["North"]})   # of that country
        self.assertContains(self.vial(self.reader), "Old Mill</a>, Acorn, <a ")   # the county is only text

    def test_what_people_wrote_stays_text(self):
        """Also in a link."""
        make_sample(vial=12, country="<b>Freedonia</b>", recordedBy="<i>Doe</i>", associatedTaxa='"><script>', locality="<u>Mill</u>")
        page = self.vial(self.reader)
        for text in ("<b>Freedonia</b>", "<i>Doe</i>", '"><script>', "<u>Mill</u>"):
            self.assertNotContains(page, text)
            self.assertContains(page, html.escape(text))

    def test_a_state_without_a_country_and_a_collector_without_a_name(self):
        make_sample(id=1, vial=12, stateProvince="North", recordedBy="Doe, Jane; ")
        page = self.vial(self.reader)
        found = {said: where for said, where in leads(page).items() if where.startswith("/samples/?")}
        self.assertEqual(found, {"North": "/samples/?state=North", "Doe, Jane": "/samples/?collector=Doe%2C+Jane"})
        self.assertNotContains(page, ', <a href="/samples/?state=North"')   # no comma for what is not known


class AboutASpeciesTests(ElsewhereCase):
    """The line under the name of a beetle."""

    def test_its_groups_images_and_samples(self):
        make_sample(id=1, vial=12, species="Fictus minor")
        self.assertEqual(self.about(self.reader), ("Madeupinae › Madeupini › Fictus", {
            "Madeupinae": "/taxonomy/?subfamily=Madeupinae", "Madeupini": "/taxonomy/?subfamily=Madeupinae&tribe=Madeupini",
            "Fictus": "/taxonomy/?subfamily=Madeupinae&tribe=Madeupini&genus=Fictus"}))   # no images, and this is its only sample
        make_beetle(taxon=self.minor)
        self.assertEqual(self.about(self.reader)[0], "Madeupinae › Madeupini › Fictus 1 image of this species")
        make_beetle(taxon=self.minor)
        make_sample(id=2, species="Fictus minor")
        said, found = self.about(self.reader)
        self.assertEqual(said, "Madeupinae › Madeupini › Fictus 2 images of this species 2 samples of this species")
        self.assertEqual(self.images_at(self.reader, found["2 images of this species"]), 2)
        self.assertEqual(self.list_at(self.reader, found["2 samples of this species"]), {1, 2})

    def test_the_numbers_are_those_behind_the_links(self):
        """Of one species, with its subspecies, and not of others with a name that begins the same."""
        names = ("Fictus minor", "Fictus minor minimus", "Fictus minorella", "Fictus major")
        entries = [self.minor, make_species("Fictus minor minimus", species="minor", subspecies="minimus"), *map(make_species, names[2:])]
        for n, name in enumerate(names):
            for _ in range(2):
                make_beetle(taxon=entries[n], depicts_specimen="Another museum 1")
            for _ in range(3):
                make_sample(species=name)
            make_sample(vial=100 + n, species=name)
        for number, said in ((100, "4 images of this species 8 samples of this species"), (101, "2 images of this species 4 samples of this species"), (102, "2 images of this species 4 samples of this species"), (103, "2 images of this species 4 samples of this species")):
            text, found = self.about(self.reader, number)
            self.assertEqual(text, f"Madeupinae › Madeupini › Fictus {said}")
            images, samples = said.split(" images of this species ")
            self.assertEqual(self.images_at(self.reader, found[f"{images} images of this species"]), int(images))
            self.assertEqual(len(self.list_at(self.reader, found[samples])), int(samples.split()[0]))

    def test_an_image_with_two_beetles_is_one_image(self):
        first = make_beetle(taxon=self.minor)
        make_beetle(taxon=self.minor, image=first.image_asset)
        make_sample(vial=12, species="Fictus minor")
        said, found = self.about(self.reader)
        self.assertEqual((said, self.images_at(self.reader, found["1 image of this species"])), ("Madeupinae › Madeupini › Fictus 1 image of this species", 1))

    def test_only_what_the_person_may_open(self):
        for _ in range(2):
            make_beetle(taxon=self.minor)
            make_sample(species="Fictus minor", public=False)
        make_sample(vial=12, species="Fictus minor")
        make_sample(species="Fictus minor", gone_since=timezone.now())   # nor is this one in the list
        self.assertEqual(self.about(self.reader)[0], "Madeupinae › Madeupini › Fictus 2 images of this species")   # nothing about the private samples
        self.assertEqual(self.about(self.insider)[0], "Madeupinae › Madeupini › Fictus 2 images of this species 3 samples of this species")
        for key in (BROWSE_IMAGES, DETAILS):
            self.assertEqual(self.about(self.without(key))[0], "Madeupinae › Madeupini › Fictus", key)
        self.assertEqual(self.about(self.without(TAXONOMY_BROWSE)), ("Madeupinae › Madeupini › Fictus 2 images of this species", {
            "2 images of this species": f"{IMAGES}?genus=Fictus&species=minor"}))   # the groups as text

    def test_a_row_for_a_group(self):
        """Its genus is the name of the group again. The images and samples "of this species" would be those that nobody could name."""
        make_species("Madeupini sp. undetermined", genus="Madeupini")
        make_species("Fictus sp. undetermined")
        for _ in range(2):
            make_sample(species="Madeupini sp. undetermined")
        make_sample(vial=12, species="Madeupini sp. undetermined")
        make_sample(vial=13, species="Fictus sp. undetermined")
        self.assertEqual(self.about(self.reader), ("Madeupinae › Madeupini", {
            "Madeupinae": "/taxonomy/?subfamily=Madeupinae", "Madeupini": "/taxonomy/?subfamily=Madeupinae&tribe=Madeupini"}))
        self.assertEqual(self.about(self.reader, 13)[0], "Madeupinae › Madeupini › Fictus")

    def test_an_entry_without_a_tribe(self):
        make_species("Solus unus", tribe="")
        make_sample(vial=12, species="Solus unus")
        self.assertEqual(self.about(self.reader), ("Madeupinae › Solus", {
            "Madeupinae": "/taxonomy/?subfamily=Madeupinae", "Solus": "/taxonomy/?subfamily=Madeupinae&genus=Solus"}))

    def test_a_name_that_is_not_in_our_list_and_no_name(self):
        make_sample(vial=12, scientificName="Fictus ignotus")
        make_sample(vial=13)
        for number in (12, 13):
            self.assertEqual(self.about(self.reader, number), (None, {}))

    def test_a_full_vial_takes_no_more_queries(self):
        def queries():
            with CaptureQueriesContext(connection) as made:
                self.vial(self.insider)
            return len(made)

        make_sample(vial=12, species="Fictus minor")
        queries()
        few = queries()
        for n in range(12):
            make_sample(vial=12, species=f"Fictus number{n}")
        queries()
        self.assertEqual(queries(), few)


class MoreAboutTests(ElsewhereCase):
    """The line above the list, when it is about one species or group."""

    def more(self, user, **asked):
        page = self.page(user, reverse("samples"), **asked)
        found = re.search(r'<p [^>]*data-testid="about-asked">(.*?)</p>', page.content.decode(), re.S)
        return found and words(found[1]), leads(page, "about-asked")

    def test_each_rank(self):
        make_beetle(taxon=self.minor)
        make_beetle(taxon=make_species("Fictus major"))
        make_beetle(taxon=make_species("Alius minor"))
        taxonomy = {"subfamily": "subfamily=Madeupinae", "tribe": "subfamily=Madeupinae&tribe=Madeupini",
                    "genus": "subfamily=Madeupinae&tribe=Madeupini&genus=Fictus", "species": "species=made-up+Fictus+minor"}
        for rank, name, number in (("subfamily", "Madeupinae", 3), ("tribe", "Madeupini", 3), ("genus", "Fictus", 2), ("species", "Fictus minor", 1)):
            images = f"{number} image{'s' if number > 1 else ''}"
            said, found = self.more(self.reader, **{rank: name})
            self.assertEqual(said, f"More about {name}: Taxonomy browser {images}")
            self.assertEqual(found["Taxonomy browser"], f"{TAXONOMY}?{taxonomy[rank]}")
            self.assertEqual(self.images_at(self.reader, found[images]), number)

    def test_it_is_about_the_smallest_of_them(self):
        self.assertEqual(self.more(self.reader, subfamily="Madeupinae", genus="fictus")[0], "More about Fictus: Taxonomy browser")
        self.assertEqual(self.more(self.reader, genus="Fictus", species=" fictus  MINOR ")[0], "More about Fictus minor: Taxonomy browser")
        self.assertEqual(self.more(self.reader, genus="Fictus", species="mino")[0], "More about Fictus: Taxonomy browser")   # a part of a name

    def test_when_there_is_nothing_to_say(self):
        for asked in ({}, {"country": "Freedonia"}, {"genus": "Ignotus"}, {"species": "ignotus"}):
            self.assertEqual(self.more(self.reader, **asked), (None, {}))
        make_beetle(taxon=self.minor)
        self.assertEqual(self.more(self.without(TAXONOMY_BROWSE), genus="Fictus"), ("More about Fictus: 1 image", {
            "1 image": f"{IMAGES}?genus=Fictus"}))
        self.assertEqual(self.more(self.without(BROWSE_IMAGES), genus="Fictus")[0], "More about Fictus: Taxonomy browser")
        neither = self.without(DETAILS)
        AreaGrant.objects.create(user=neither, area=TAXONOMY_BROWSE, allowed=False)
        self.assertEqual(self.more(neither, genus="Fictus"), (None, {}))


class ToolsTests(ElsewhereCase):
    """Next to the box with the species, for who is not sure what a beetle is."""
    AI = "IBBI-AI looks at a photo"

    def setUp(self):
        super().setUp()
        editing.start()
        make_species("Fictus sp. undetermined")

    def tools(self, page, *args, user=None):
        return leads(self.page(user or self.superuser, reverse(page, args=args)), "tools")

    def test_for_a_beetle_with_a_species(self):
        make_sample(id=1, vial=12, species="Fictus minor", country="Freedonia")
        everywhere = {self.AI: f"{reverse('tool_classify')}?keep_image=0", "Identification key": reverse("ai_key"),
                      "Taxonomy browser": f"{TAXONOMY}?subfamily=Madeupinae&tribe=Madeupini&genus=Fictus"}
        self.assertEqual(self.tools("samples_identify", 1), everywhere)
        make_beetle(taxon=self.minor, depicts_specimen="Vial_12")
        for page in ("samples_identify", "samples_edit_beetle"):
            self.assertEqual(self.tools(page, 1), {"Images of this vial": "/samples/vial/12/#sample-images"} | everywhere, page)
        self.assertContains(self.vial(self.superuser), 'id="sample-images"')

    def test_only_what_is_in_no_vial_has_images_of_its_own(self):
        """An image of a vial can be one of another beetle in it."""
        make_sample(id=1, country="Freedonia")
        make_beetle(depicts_specimen="UFFE 1")
        self.assertEqual(self.tools("samples_identify", 1)["Its images"], "/samples/record/1/#sample-images")
        self.assertContains(self.page(self.superuser, reverse("samples_record", args=[1])), 'id="sample-images"')

    def test_a_photo_of_a_sample_is_not_kept(self):
        """It can be of one that is not public. The page of the AI has a tick for that, and who comes from here finds it ticked."""
        make_sample(id=1, country="Freedonia")
        page = self.page(self.superuser, self.tools("samples_identify", 1)[self.AI])
        self.assertContains(page, 'id="dontKeep"')
        self.assertContains(page, "get('keep_image') === '0'")

    def test_when_only_its_group_is_known_the_key_starts_there(self):
        make_sample(id=1, species="Fictus sp. undetermined", country="Freedonia")
        found = self.tools("samples_identify", 1)["Identification key"]
        self.assertEqual(found, f"{reverse('ai_key')}?scope=genus%3AFictus")
        self.page(self.superuser, found)

    def test_for_a_beetle_that_is_not_there_yet_or_has_no_name(self):
        """A beetle that is added beside another one is not that one: its species says nothing. But an image of the vial can be one of it."""
        make_sample(id=1, vial=12, species="Fictus sp. undetermined", country="Freedonia")
        make_sample(id=2, vial=13, country="Freedonia")
        make_sample(id=3, vial=14, country="Freedonia")
        for specimen in ("Vial_12", "UFFE 3"):
            make_beetle(depicts_specimen=specimen)
        everywhere = {self.AI: f"{reverse('tool_classify')}?keep_image=0", "Identification key": reverse("ai_key"), "Taxonomy browser": TAXONOMY}
        for page, *args in (("samples_add_vial",), ("samples_identify", 2), ("samples_add_beetle", 2), ("samples_add_beetle", 3)):
            self.assertEqual(self.tools(page, *args), everywhere, (page, args))
        self.assertEqual(self.tools("samples_add_beetle", 1), {"Images of this vial": "/samples/vial/12/#sample-images"} | everywhere)
        page = self.page(self.superuser, reverse("samples_add_vial"), like=1)   # that is another vial
        self.assertEqual(leads(page, "tools"), everywhere)

    def test_only_where_a_species_is_asked_for(self):
        make_sample(id=1, vial=12, country="Freedonia")
        for page in ("samples_edit_vial", "samples_move", "samples_remove"):
            self.assertEqual(self.tools(page, 1), {}, page)

    def test_only_the_tools_that_the_person_may_open(self):
        make_sample(id=1, vial=12, species="Fictus minor", country="Freedonia")
        make_beetle(taxon=self.minor, depicts_specimen="Vial_12")
        everything = {"Images of this vial", self.AI, "Taxonomy browser"}   # the key is still for superusers
        self.assertEqual(self.tools("samples_identify", 1, user=person("editor", SAMPLES_EDIT, AI_IDENTIFY)).keys(), everything)
        for key, tool in ((TAXONOMY_BROWSE, "Taxonomy browser"), (BROWSE_IMAGES, "Images of this vial"), (AI_IDENTIFY, self.AI)):
            some = person(f"no {tool}", SAMPLES_EDIT, *{AI_IDENTIFY} - {key})
            AreaGrant.objects.create(user=some, area=key, allowed=False)
            self.assertEqual(self.tools("samples_identify", 1, user=some).keys(), everything - {tool})

    def test_they_open_beside_what_somebody_is_writing(self):
        make_sample(id=1, vial=12, species="Fictus minor", country="Freedonia")
        page = self.page(self.superuser, reverse("samples_identify", args=[1])).content.decode()
        [part] = re.findall(r'<p [^>]*data-testid="tools">(.*?)</p>', page, re.S)
        self.assertEqual(part.count("<a "), part.count('target="_blank"'))


class ForAPhotoTests(ElsewhereCase):
    """What to write with a photo, so that it is found here: for who may upload images."""

    def said(self, user, address, number):
        page = self.page(user, reverse(address, args=[number])).content.decode()
        found = re.search(r'data-testid="for-a-photo">.*?<code [^>]*>(.*?)</code>.*?data-copy-id="(.*?)"', page, re.S)
        return found and found[1] == found[2] and found[1]

    def test_the_specimen_id_that_makes_it_appear(self):
        make_sample(id=1, vial=12, species="Fictus minor")
        make_sample(id=2, species="Fictus minor")
        uploader = person("uploader", SAMPLES_BROWSE, UPLOAD)
        for address, number, written in (("samples_vial", 12, "Vial_12"), ("samples_record", 2, "UFFE 2")):
            self.assertEqual(self.said(uploader, address, number), written)
            self.assertIs(self.said(self.reader, address, number), None)   # who cannot upload does not read about it
            self.assertNotContains(self.page(self.reader, reverse(address, args=[number])), "sample-images")
            image = make_beetle(depicts_specimen=written)
            self.assertContains(self.page(self.reader, reverse(address, args=[number])), reverse("beetle_detail", args=[image.id]))

    def test_an_empty_vial_asks_for_no_photo(self):
        editor = person("editor", SAMPLES_EDIT, UPLOAD)
        make_sample(id=1, vial=12, species="Fictus minor", country="Freedonia")
        self.assertEqual(self.said(editor, "samples_vial", 12), "Vial_12")
        editing.start()
        editing.remove(1, "It was lost", editor)
        self.assertContains(self.vial(editor), "This vial is empty.")
        self.assertIsNone(self.said(editor, "samples_vial", 12))


class CountTests(LinksCase):
    def test_nothing_is_asked_when_there_is_nothing_to_count(self):
        make_sample(vial=12, scientificName="Fictus ignotus")
        self.vial_of = self.page(self.reader, reverse("samples_vial", args=[12]))   # who may do what is known now
        with self.assertNumQueries(0):
            self.assertEqual(elsewhere.count_each(Project.objects.all(), "pk", []), [])
            self.assertEqual(elsewhere.of_entries([], self.vial_of.wsgi_request.user), {})
