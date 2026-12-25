"""
The samples on the gallery's own pages: of a species and its groups in the Taxonomy Browser, and at a specimen ID in the Image browser,
in Multi-validate and in Annotate. Who sees them there, and that a private sample leaves no trace.
"""
import html
import re
from urllib.parse import parse_qs

from django.conf import settings
from django.db import connection
from django.test import SimpleTestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from beetlesgallery.beetles_app.areas import ANNOTATE, BULK_VALIDATE, SAMPLES_BROWSE, SAMPLES_PRIVATE, TAXONOMY_EDIT_AREAS
from beetlesgallery.beetles_app.models import AreaGrant, KnowledgeRelease
from beetlesgallery.beetles_app.testing import make_beetle, make_image

from . import links
from .templatetags.lab_links import MOST_COUNTRIES
from .test_links import LinksCase, without_tokens, words as spaced
from .testing import make_sample, make_species, person

THERE = "taxon-samples"   # the data-testid of the part "Samples" on the page of a species or a group


def words(page):
    """What somebody reads in it."""
    return re.sub(r" ([:,.])", r"\1", html.unescape(spaced(page)))


def about_samples(queries):
    """The questions to the database that were about samples."""
    return [query["sql"] for query in queries if '"lab_' in query["sql"]]


class TaxonomyCase(LinksCase):
    """`where` is a species ID, or (rank, name) of a group. A group also has a page of its own, not beside the tree."""
    panel, page_of_its_own = {"panel": "1"}, {}

    def there(self, user, where, **query):
        species = isinstance(where, str)
        return self.page(user, reverse("species_page" if species else "group_page", args=[where] if species else where), **query)

    def part(self, user, where, **query):
        """The words of the part "Samples", or None."""
        found = re.search(rf'data-testid="{THERE}">(.*?)</details>', self.there(user, where, **query).content.decode(), re.S)
        return found and words(found[1])

    def leads(self, user, where):
        """{what a link in that part says: where it goes}."""
        found = re.search(rf'data-testid="{THERE}">(.*?)</details>', self.there(user, where, panel="1").content.decode(), re.S)
        return {words(said): html.unescape(address) for address, said in re.findall(r'<a [^>]*?href="([^"]*)"[^>]*>(.*?)</a>', found[1], re.S)}

    def list_at(self, user, address):
        """The record numbers in the list of samples at this address."""
        path, _, query = address.partition("?")
        return sorted(line["sample"].pk for line in self.page(user, path, **parse_qs(query)).context.get("lines", []))


class SamplesOfATaxonTests(TaxonomyCase):
    def setUp(self):
        super().setUp()
        self.tiny = make_species("Fictus minor minimus", species="minor", subspecies="minimus")
        make_sample(id=1, species="Fictus minor", country="Freedonia", eventDate="2017-06/2018-02-03")
        make_sample(id=2, species="Fictus minor")
        make_sample(id=3, species="Fictus minor", country="Sylvania", eventDate="2019/2020")
        make_sample(id=4, species="Fictus minor minimus", country="Freedonia & Co")
        make_sample(id=5, species="Fictus minorella", eventDate="2011")
        make_sample(id=6, species="Alius unus", country="Freedonia")
        make_sample(id=7, scientificName="Fictus minor ignotus", country="Freedonia")   # not in our list, so of no species there

    def test_the_numbers_are_those_of_the_list(self):
        """Of the species with its subspecies, and of each group. Every link is followed."""
        for where, records, years in (
                (self.minor.valid_species_id, [1, 2, 3, 4], "2017 to 2020"), (self.tiny.valid_species_id, [4], ""),
                (("genus", "Fictus"), [1, 2, 3, 4, 5], "2011 to 2020"), (("tribe", "Madeupini"), [1, 2, 3, 4, 5, 6], "2011 to 2020"),
                (("subfamily", "Madeupinae"), [1, 2, 3, 4, 5, 6], "2011 to 2020")):
            found = self.leads(self.reader, where)
            [(see, address)] = [lead for lead in found.items() if lead[0].startswith("See ")]
            self.assertEqual(see, f"See all {len(records)} samples" if len(records) > 1 else "See the sample", where)
            self.assertEqual(self.list_at(self.reader, address), records, where)
            for how in (self.panel, self.page_of_its_own)[:1 if isinstance(where, str) else 2]:
                self.assertTrue(self.part(self.reader, where, **how).startswith(
                    f"Samples {len(records)} sample{'s' if len(records) > 1 else ''} {see}" + (f", collected {years}" if years else "")), where)
            of_countries = 0
            for said, address in found.items():
                if said != see:
                    country, number = re.fullmatch(r"(.+) (\d+) samples?", said).groups()
                    its = self.list_at(self.reader, address)
                    self.assertEqual(len(its), int(number), (where, country))
                    self.assertLessEqual(set(its), set(records))
                    of_countries += len(its)
            nowhere = re.search(r"No country given (\d+) sample", self.part(self.reader, where, **self.panel))
            self.assertEqual(of_countries + int(nowhere[1] if nowhere else 0), len(records), where)

    def test_they_stand_above_what_was_written_about_it(self):
        """Not below a dozen folded parts."""
        def assertAbove(where, literature):
            page = self.there(self.reader, where, panel="1").content.decode()
            self.assertEqual(page.count(f'data-testid="{THERE}"'), 1, where)
            self.assertLess(page.index(f'data-testid="{THERE}"'), page.index(f'data-testid="{literature}"'), where)

        assertAbove(("genus", "Fictus"), "glance-collapsible")
        KnowledgeRelease.objects.create(version="made-up")
        for where in (("genus", "Fictus"), self.minor.valid_species_id):
            assertAbove(where, "taxon-facts")

    def test_the_country_with_the_most_is_first(self):
        make_sample(id=8, species="Alius unus", country="Freedonia")
        self.assertEqual(self.part(self.reader, ("tribe", "Madeupini")),
                         "Samples 7 samples See all 7 samples, collected 2011 to 2020 Freedonia 3 samples No country given 2 samples "
                         "Freedonia & Co 1 sample Sylvania 1 sample")

    def test_many_countries(self):
        for n in range(MOST_COUNTRIES):
            make_sample(species="Alius duo", country=f"Land {n}")
        page = self.there(self.reader, "made-up Alius duo", panel="1")
        self.assertNotContains(page, "Show all")
        make_sample(species="Alius duo")
        self.assertIn(f"Show all {MOST_COUNTRIES + 1} countries", self.part(self.reader, "made-up Alius duo", panel="1"))
        self.assertContains(self.there(self.reader, "made-up Alius duo", panel="1"), "<li hidden>", count=1)

    def test_who_sees_them(self):
        genus = ("genus", "Fictus")
        for where, panel in ((self.minor.valid_species_id, self.panel), (genus, self.panel), (genus, self.page_of_its_own)):
            for user in (self.reader, self.insider, self.superuser):
                self.assertIn("samples", self.part(user, where, **panel))
            for user in (self.user, self.staff):
                self.there(user, where, **panel)
                with CaptureQueriesContext(connection) as asked:
                    page = self.there(user, where, **panel)
                self.assertEqual(about_samples(asked), [])
                for word in (THERE, "kg-samples", "/samples/", "Sylvania"):
                    self.assertNotContains(page, word)

    def test_private_samples_leave_no_trace(self):
        """For whoever may not see them the pages are the same, letter for letter, as before there were any."""
        solus, genus, tribe = "made-up Alius solus", ("genus", "Alius"), ("tribe", "Madeupini")
        places = [(where, self.panel) for where in (self.minor.valid_species_id, solus, genus, tribe)] + [
            (where, self.page_of_its_own) for where in (genus, tribe)]
        make_species("Alius solus")
        before = [without_tokens(self.there(self.reader, where, **panel).content.decode()) for where, panel in places]
        self.assertIsNone(self.part(self.reader, solus, **self.panel))
        for species in ("Fictus minor", "Alius solus"):
            make_sample(species=species, country="Ruritania", eventDate="1999", public=False)
            make_sample(species=species, country="Ruritania", eventDate="1999", gone_since="2026-01-01T00:00:00Z")
        self.assertEqual([without_tokens(self.there(self.reader, where, **panel).content.decode()) for where, panel in places], before)
        self.assertEqual(self.part(self.insider, solus, **self.panel), "Samples 1 sample See the sample, collected 1999 Ruritania 1 sample")

    def test_not_where_facts_are_edited(self):
        editor = person("editor", SAMPLES_BROWSE, *TAXONOMY_EDIT_AREAS)
        self.assertIsNotNone(self.part(editor, self.minor.valid_species_id, panel="1"))
        self.assertIsNone(self.part(editor, self.minor.valid_species_id, panel="1", edit="1"))

    def test_nothing_for_a_subtribe(self):
        """The list has no filter for it."""
        make_sample(species="Fictus quartus")
        make_species("Fictus quartus").__class__.objects.filter(genus="Fictus").update(subtribe="Fictina")
        self.assertIsNone(self.part(self.reader, ("subtribe", "Fictina")))

    def test_no_cache_on_the_way_may_keep_the_page(self):
        genus = ("genus", "Fictus")
        for where, panel in ((self.minor.valid_species_id, self.panel), (genus, self.panel), (genus, self.page_of_its_own)):
            self.assertIn("no-store", self.there(self.reader, where, **panel)["Cache-Control"], (where, panel))
        self.assertNotIn("no-store", self.there(self.user, genus).get("Cache-Control", ""))   # as before


class ImageBrowserTests(LinksCase):
    def setUp(self):
        super().setUp()
        self.written = ("Vial_12", "UFFE 34", "vial 56", "Another museum 12")
        for specimen_id in self.written:
            make_beetle(taxon=self.minor, depicts_specimen=specimen_id)
        make_sample(id=1, vial=12, species="Fictus minor")
        make_sample(id=34, species="Fictus minor")

    def browser(self, user, **query):
        return self.page(user, reverse("beetles_image_browser"), **(query or {"ssr": "1"}))

    def leads(self, user, **query):
        """{specimen ID: where it goes}, "" for one that is only text."""
        page = self.browser(user, **query).content.decode()
        found = re.findall(r">Specimen ID</dt>\s*<dd [^>]*>(.*?)</dd>", page, re.S)
        return {words(cell): "".join(re.findall(r'href="([^"]*)"', cell)) for cell in found}

    def test_the_specimen_id_leads_to_the_sample(self):
        there = {"Vial_12": "/samples/vial/12/", "UFFE 34": "/samples/record/34/", "vial 56": "", "Another museum 12": ""}
        for user in (self.reader, self.insider, self.superuser):
            self.assertEqual(self.leads(user), there)
        self.assertEqual(self.page(self.reader, there["Vial_12"]).status_code, 200)

    def test_nobody_else_sees_a_difference(self):
        for user in (self.user, self.staff):
            self.browser(user)
            with CaptureQueriesContext(connection) as asked:
                self.assertEqual(self.leads(user), dict.fromkeys(self.written, ""))
            self.assertEqual(about_samples(asked), [])

    def test_a_private_sample_leaves_no_trace(self):
        before = without_tokens(self.browser(self.reader).content.decode())
        make_sample(id=3, vial=56, species="Fictus minor", public=False)
        self.assertEqual(without_tokens(self.browser(self.reader).content.decode()), before)
        self.assertEqual(self.leads(self.insider)["vial 56"], "/samples/vial/56/")

    def test_one_question_for_all_of_them(self):
        """And none when no image on the page has a number of the lab."""
        def asked(**query):
            with CaptureQueriesContext(connection) as made:
                self.browser(self.reader, **query)
            return len(about_samples(made))

        self.browser(self.reader)
        self.assertEqual(asked(), 1)
        self.assertEqual(asked(ssr="1", q="Another museum"), 0)
        for n in range(60, 66):
            make_beetle(taxon=self.minor, depicts_specimen=f"Vial_{n}")
            make_sample(vial=n, species=f"Fictus number{n}")
        self.browser(self.reader)
        self.assertEqual(asked(), 1)

    def test_what_people_wrote_stays_text(self):
        make_beetle(taxon=self.minor, depicts_specimen="<b>Vial_12</b>")
        page = self.browser(self.reader)
        self.assertNotContains(page, "<b>Vial_12</b>")
        self.assertContains(page, "&lt;b&gt;Vial_12&lt;/b&gt;")

    def test_no_cache_on_the_way_may_keep_the_page(self):
        self.assertIn("no-store", self.browser(self.reader)["Cache-Control"])
        self.assertNotIn("no-store", self.browser(self.user).get("Cache-Control", ""))   # as before


class MultiValidateTests(LinksCase):
    def setUp(self):
        super().setUp()
        AreaGrant.objects.bulk_create([AreaGrant(user=user, area=BULK_VALIDATE) for user in (self.user, self.reader, self.insider)])

    def cards(self, user):
        """{specimen ID on a card: [(what the lab says there, whether it is a warning)]}."""
        page = self.page(user, reverse("bulk_validate"), ssr="1").content.decode()
        found = {}
        for card in page.split(">Specimen ID</dt>")[1:]:
            specimen_id = words(re.search(r"<dd [^>]*>(.*?)</dd>", card, re.S)[1])
            found[specimen_id] = [(words(said), "text-amber-700" in about)
                                  for about, said in re.findall(r'<dd data-testid="bulk-lab"([^>]*)>(.*?)</dd>', card, re.S)]
        return found

    def image(self, *specimen_ids, taxon=None):
        image = make_image()
        for specimen_id in specimen_ids:
            make_beetle(image=image, taxon=taxon or self.minor, depicts_specimen=specimen_id, bbox="unvalidated", aspect="dorsal")
        return image

    def test_what_the_lab_says(self):
        self.image("Vial_12")
        self.image("UFFE 34")
        self.image("vial 56")
        self.image("Vial_78")
        self.image("Another museum 12")
        make_sample(id=1, vial=12, species="Fictus minor")
        make_sample(id=34, species="Alius unus")
        make_sample(id=3, vial=56, scientificName="Fictus ignotus")
        make_sample(id=4, vial=78)
        for user in (self.reader, self.insider):
            self.assertEqual(self.cards(user), {
                "Vial_12": [("Vial 12: Fictus minor", False)], "UFFE 34": [("Record 34: Alius unus", True)],
                "vial 56": [("Vial 56: Fictus ignotus", False)], "Vial_78": [("Vial 78: not identified", False)], "Another museum 12": []})

    def test_a_vial_with_several_beetles(self):
        """Each kind once, and not too many. It warns only when none of them can be the beetle of the image."""
        self.image("Vial_12")
        self.image("Vial_13")
        for species in ("Alius unus", "Alius duo", "Alius unus"):
            make_sample(vial=12, species=species)
        self.image("Vial_14")
        for name in ("Ignotus unus", "Ignotus duo", "Ignotus unus"):   # not in our list
            make_sample(vial=14, scientificName=name)
        self.assertEqual(self.cards(self.reader)["Vial_14"], [("Vial 14: Ignotus unus, Ignotus duo", False)])
        for n in range(links.MOST_KINDS):
            make_sample(vial=13, species=f"Alius number{n}")
        self.assertEqual(self.cards(self.reader)["Vial_12"], [("Vial 12: Alius unus, Alius duo", True)])
        self.assertEqual(self.cards(self.reader)["Vial_13"], [("Vial 13: Alius number0, Alius number1, Alius number2", True)])
        make_sample(vial=13, species="Alius last")
        make_sample(vial=13, species="Fictus minor")
        self.assertEqual(self.cards(self.reader)["Vial_13"], [("Vial 13: Alius number0, Alius number1, Alius number2 and 2 more", False)])

    def test_an_image_with_several_beetles(self):
        image = self.image("Vial_12", "vial 0012", "Vial_13")
        make_beetle(image=image, taxon=make_species("Alius unus"), depicts_specimen="Vial_12", bbox="unvalidated", aspect="dorsal")
        make_sample(vial=12, species="Fictus minor")
        make_sample(vial=13, species="Fictus minor")
        [said] = self.cards(self.reader).values()
        self.assertCountEqual(said, [("Vial 12: Fictus minor", True), ("Vial 13: Fictus minor", False)])   # one of the beetles is another

    def test_who_sees_it(self):
        self.image("Vial_12")
        make_sample(vial=12, species="Alius unus")
        self.cards(self.user)
        with CaptureQueriesContext(connection) as asked:
            self.assertEqual(self.cards(self.user), {"Vial_12": []})
        self.assertEqual(about_samples(asked), [])

    def test_a_private_sample_leaves_no_trace(self):
        self.image("Vial_12")

        def page():
            return without_tokens(self.page(self.reader, reverse("bulk_validate"), ssr="1").content.decode())

        make_species("Alius unus")
        before = page()
        make_sample(vial=12, species="Alius unus", public=False)
        self.assertEqual(page(), before)
        self.assertEqual(self.cards(self.insider), {"Vial_12": [("Vial 12: Alius unus", True)]})

    def test_the_page_leaves_a_warning_its_colour(self):
        """A rule in the page is stronger than text-amber-700, so its own colour for these lines must not reach a warning."""
        rules = re.findall(r"(\.bv-dl dd[^{]*)\{([^}]*)\}", self.page(self.reader, reverse("bulk_validate")).content.decode())
        self.assertEqual([where.strip() for where, what in rules if "color:" in what], [".bv-dl dd:not(.text-amber-700)"])

    def test_no_cache_on_the_way_may_keep_the_page(self):
        self.assertIn("no-store", self.page(self.reader, reverse("bulk_validate"), ssr="1")["Cache-Control"])
        self.assertNotIn("no-store", self.page(self.user, reverse("bulk_validate"), ssr="1").get("Cache-Control", ""))


class AnnotateTests(LinksCase):
    def test_the_hint_is_there_for_who_may_browse_samples(self):
        both = person("both", ANNOTATE, SAMPLES_BROWSE)
        page = self.page(both, reverse("tool_annotate")).content.decode()
        self.assertEqual((page.count("<lab-sample "), page.count("js/lab_sample.js")), (1, 1))
        self.assertIn(f'data-url="{reverse("samples_of")}"', page)
        page = self.page(person("only this", ANNOTATE), reverse("tool_annotate"))
        for word in ("lab-sample", "lab_sample", "/samples/"):
            self.assertNotContains(page, word)


class SamplesOfTests(LinksCase):
    """/samples/of/?specimen=…, for the hint in Annotate."""

    def of(self, specimen, user=None):
        return words(self.page(user or self.reader, reverse("samples_of"), specimen=specimen).content.decode())

    def test_what_it_says(self):
        make_sample(id=1, vial=12, species="Fictus minor", locality="Old Mill", country="Freedonia", eventDate="2019-06")
        make_sample(id=2, vial=12)
        make_sample(id=34, scientificName="Fictus ignotus")
        for specimen, said in (("Vial_12", "Vial 12: Fictus minor, not identified. Old Mill, Freedonia, June 2019"),
                               (" vial 0012 ", "Vial 12: Fictus minor, not identified. Old Mill, Freedonia, June 2019"),
                               ("UFFE 2", "Record 2, in vial 12: not identified. Old Mill, Freedonia, June 2019"), ("UFFE 34", "Record 34: Fictus ignotus"),
                               ("Vial_13", "Samples has no vial 13."), ("uffe:99", "Samples has no record 99."),
                               ("Another museum 12", ""), ("", ""), ("12", ""), ("Vial_" + "9" * 40, "")):
            self.assertEqual(self.of(specimen), said, specimen)
        self.assertEqual(words(self.page(self.reader, reverse("samples_of")).content.decode()), "")

    def test_a_private_sample_answers_like_none(self):
        make_sample(id=1, vial=12, species="Fictus minor", public=False)
        make_sample(id=2, vial=13, species="Fictus minor", gone_since="2026-01-01T00:00:00Z")
        self.assertEqual([self.of(specimen) for specimen in ("Vial_12", "UFFE 1", "Vial_13", "UFFE 2")],
                         ["Samples has no vial 12.", "Samples has no record 1.", "Samples has no vial 13.", "Samples has no record 2."])
        self.assertEqual(self.of("Vial_12", self.insider), "Vial 12: Fictus minor")

    def test_who_may_ask(self):
        make_sample(vial=12, species="Fictus minor")
        url = reverse("samples_of")
        self.assertRedirectsToLogin(self.client.get(url, {"specimen": "Vial_12"}))   # lab_sample.js does not show that page
        for user, status in ((self.user, 403), (self.staff, 403), (person("lab", SAMPLES_PRIVATE), 200)):
            self.client.force_login(user)
            answer = self.client.get(url, {"specimen": "Vial_12"})
            self.assertEqual(answer.status_code, status, user)
            self.assertEqual(b"Fictus" in answer.content, status == 200)
        self.assertIn("no-store", answer["Cache-Control"])
        self.assertEqual(self.client.post(url, {"specimen": "Vial_12"}).status_code, 405)

    def test_what_people_wrote_stays_text(self):
        make_sample(vial=12, scientificName="<b>Fictus</b>", locality="<i>Mill</i>")
        page = self.page(self.reader, reverse("samples_of"), specimen="Vial_12")
        for text in ("<b>Fictus</b>", "<i>Mill</i>"):
            self.assertNotContains(page, text)
            self.assertContains(page, html.escape(text))


class EveryPageTests(SimpleTestCase):
    def test_a_browser_can_keep_it_for_back(self):
        """Firefox loads a page again when something in it listens for being left. Only a form does, because it has something to ask."""
        for file in ("static/js/page_tabs.js", "templates/base.html"):
            with self.subTest(file=file):
                self.assertNotIn("beforeunload", (settings.BASE_DIR / "beetlesgallery" / file).read_text(encoding="utf-8"))
