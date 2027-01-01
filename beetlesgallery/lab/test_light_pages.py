"""
The pages of Samples look like the rest of the site and have little text: what helps somebody stands behind the info button beside the
title (docs/design_theme.md, templatetags/lab_info.py), and only what they can use.
"""
import re
from html import unescape

from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils.html import strip_tags

from beetlesgallery.beetles_app.areas import SAMPLES_BROWSE, SAMPLES_BULK, SAMPLES_DOWNLOAD, SAMPLES_EDIT, SAMPLES_LOAD, SAMPLES_NAMES, SAMPLES_PRIVATE, UPLOAD
from beetlesgallery.beetles_app.testing import PageBehaviourCase

from . import editing, names, storage
from .models import Load, Sample, Vial
from .table import COLUMNS
from .testing import make_sample, make_species, person

LONGEST = 260   # letters of one tip or paragraph: three lines on a screen


def words(html):
    """What people read of it."""
    return " ".join(unescape(strip_tags(html)).split())


def tips(page):
    """{the heading of a tip: the tip} of the panel behind the info button."""
    panel = re.search(r'<dialog id="samples-info-dialog".*?</dialog>', page.content.decode(), re.S)[0]
    return {words(heading): words(tip) for heading, tip in re.findall(r"<dt>(.*?)</dt>\s*<dd>(.*?)</dd>", panel, re.S)}


class LightPagesCase(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        make_species("Fictus minor", scientific_name_authority="Doe, 1900")
        make_species("Fictus major", scientific_name_authority="Roe, 1910")
        self.sample = make_sample(12, species="Fictus minor", country="Norway", locality="Old Mill", individualCount=3)
        self.client.force_login(self.superuser)

    def get(self, name, *args, asked=""):
        page = self.client.get(reverse(name, args=args) + asked)
        self.assertEqual(page.status_code, 200, (name, args, asked))
        return page

    def all_pages(self):
        """Every page of the section, as it is for who may do everything."""
        editing.start(self.superuser)
        record = self.sample.pk
        pages = [("samples", "", ()), ("samples", "?q=Fictus&country=Norway", ()), ("samples_vial", "", (12,)), ("samples_names", "", ()), ("samples_compare", "", ()),
                 ("samples_data", "", ()), ("samples_edit_all", "?country=Norway", ()), ("samples_labels", "", ()), ("samples_labels", "?vial=12", ()), ("samples_add_vial", "", ()), ("samples_add_vial", f"?like={record}", ())]
        pages += [(f"samples_{form}", "", (record,)) for form in ("add_beetle", "edit_vial", "edit_beetle", "identify", "move", "remove")]
        for kind, name in ((Load.Kind.COPY, "samples_load"), (Load.Kind.TABLE, "samples_edits"), (Load.Kind.NEW, "samples_edits")):
            for state in Load.State.values:
                if kind in Load.TABLES or state != Load.State.UNDONE:
                    pages.append((name, "", (Load.objects.create(kind=kind, file_name="a file.csv", by=self.superuser, state=state).pk,)))
        *_, box = storage.add({"Lab > Box 1": [[1, 100]], "Museum of Nowhere": ()}, self.superuser)[:2]
        pages += [("samples_storage", "", ()), ("samples_storage", "?q=12", ()), ("samples_storage_add", "", ()), ("samples_storage_add", f"?after={box}", ())]
        pages += [("samples_storage_add_many", "", ()), *((f"samples_storage_{page}", "", (box,)) for page in ("place", "edit", "remove"))]
        for name, asked, args in pages:
            yield f"{name} {args} {asked}", self.get(name, *args, asked=asked)


class EveryPageTests(LightPagesCase):
    def test_each_page_has_the_info_button_and_its_panel(self):
        for name, page in self.all_pages():
            with self.subTest(page=name):
                html = page.content.decode()
                buttons = re.findall(r'<button[^>]*data-testid="samples-info-btn"[^>]*>.*?</button>', html, re.S)
                self.assertEqual((len(buttons), html.count('<dialog id="samples-info-dialog"')), (1, 1))
                self.assertIn('data-info-dialog-open="samples-info-dialog"', buttons[0])
                self.assertEqual(words(buttons[0]), "")   # only the sign
                self.assertRegex(buttons[0], r'aria-label="How [^"]+ works"')
                title_row = re.search(r'<div class="page-title-row.*?data-testid="samples-info-btn"', html, re.S)[0]
                self.assertEqual(title_row.count('<h1 class="page-title">'), 1)
                self.assertTrue(tips(page))
                for heading, tip in tips(page).items():
                    self.assertTrue(heading and tip)
                    self.assertLess(len(tip), LONGEST, tip)

    def test_no_page_is_heavy_with_text(self):
        for name, page in self.all_pages():
            with self.subTest(page=name):
                html = re.sub(r"<(dialog|details|script)\b.*?</\1\b[^>]*>", "", page.content.decode().split("<main", 1)[1], flags=re.S | re.I)
                self.assertEqual(html.count("<h1"), 1)
                intros = [words(text) for text in re.findall(r'<p class="page-intro[^"]*"[^>]*>(.*?)</p>', html, re.S)]
                self.assertLess(len(intros), 2)
                for text in map(words, re.findall(r"<p\b[^>]*>(.*?)</p>", html, re.S)):
                    self.assertLess(len(text), LONGEST, text)
                for text in intros:
                    self.assertLess(len(text), 120, text)
                self.assertNotRegex(words(html), " [\u2013\u2014] ")

    def test_what_stands_behind_the_button_is_for_who_reads_it(self):
        def headings(*switches, page=("samples",)):
            self.client.force_login(person(f"person {get_user_model().objects.count()}", *switches))
            return {*tips(self.get(*page))}
        always = {"What is here", "Search & filters", "Not in our list", "Private samples"}
        self.assertEqual(headings(SAMPLES_BROWSE), always)
        self.assertEqual(headings(SAMPLES_PRIVATE), always | {"Download"})
        self.assertEqual(headings(SAMPLES_DOWNLOAD), always | {"Download"})
        self.assertEqual(headings(SAMPLES_EDIT), always | {"Download", "Labels"})
        self.assertEqual(headings(SAMPLES_BULK), always | {"Download", "Edit all", "Labels"})
        vial = ("samples_vial", 12)
        self.assertEqual(headings(SAMPLES_BROWSE, page=vial), {"Vials and samples", "Collecting event"})
        self.assertEqual(headings(SAMPLES_BROWSE, UPLOAD, page=vial), {"Vials and samples", "Collecting event", "Images"})
        self.assertEqual(headings(SAMPLES_EDIT, page=vial), {"Vials and samples", "Collecting event", "Edit, or identify again", "Images"})
        data = ("samples_data",)
        self.assertEqual(headings(SAMPLES_BULK, page=data), {"Edit many samples"})
        self.assertEqual(headings(SAMPLES_LOAD, page=data), {"Load samples", "Darwin Core Archive", "The lab's old site"})
        editing.start(self.superuser)
        self.assertEqual(headings(SAMPLES_BULK, page=data), {"Add many samples", "Edit many samples"})
        add = ("samples_add_vial",)
        self.assertEqual(headings(SAMPLES_BULK, page=add) - headings(SAMPLES_EDIT, page=add), {"Many at once"})

    def test_whom_to_ask(self):
        """The list has no text about what somebody may not do. The panel says whom to ask."""
        for switch, said in ((SAMPLES_BROWSE, "ask an administrator for “See private samples”"), (SAMPLES_PRIVATE, "ask an administrator for “Download samples”")):
            self.client.force_login(person(switch, switch))
            page = self.get("samples")
            self.assertContains(page, said, count=1)
            self.assertIn(said, " ".join(tips(page).values()))
            self.assertEqual(page.content.decode().count("ask an administrator"), 1)

    def test_names_and_compare_say_what_is_in_each_list(self):
        self.client.force_login(person("names", SAMPLES_NAMES, SAMPLES_BROWSE))
        self.assertEqual([*tips(self.get("samples_names"))], ["To decide", "Decided", "Found", "Not in our list"])
        self.assertEqual([*tips(self.get("samples_compare"))], ["Different", "Only at the lab", "Only here", "To correct a name"])


class BrowseTests(LightPagesCase):
    def drawer(self, asked=""):
        """(whether the filters are open, what the button says)"""
        html = self.get("samples", asked=asked).content.decode()
        button = re.search(r'<button type="button" id="toggle-filters".*?</button>', html, re.S)[0]
        is_open = 'aria-expanded="true"' in button
        self.assertEqual(is_open, not re.search(r'<div id="sample-filters" class="[^"]*\bhidden\b', html))
        return is_open, words(button)

    def test_the_filters_are_closed_until_somebody_opens_them(self):
        self.assertEqual(self.drawer(), (False, "Filters"))
        self.assertEqual(self.drawer("?q=Fictus"), (False, "Filters"))   # the search box is no filter
        self.assertEqual(self.drawer("?q=Fictus&country=Norway&genus=Fictus"), (False, "Filters · 2"))
        self.assertEqual(self.drawer("?from=30+Feb+2017"), (True, "Filters · 1"))   # there is something to correct in them

    def test_what_was_asked_can_be_taken_away_one_by_one(self):
        page = self.get("samples", asked="?q=Fictus&country=Norway&page=2").content.decode()
        chips = dict(re.findall(r'<a href="\?([^"]*)"[^>]*title="Click to remove filter"[^>]*>(.*?)</a>', page, re.S))
        self.assertEqual({words(text): without for without, text in chips.items()}, {"Text: Fictus×": "country=Norway", "Country: Norway×": "q=Fictus"})

    def test_what_is_made_up_on_staging(self):
        self.assertNotContains(self.get("samples"), 'data-testid="made-up"')
        with self.settings(STAGING=True):
            self.assertContains(self.get("samples"), "The samples on this staging site are made up.")


class ManySamplesTests(LightPagesCase):
    def test_the_columns_of_a_table_are_explained(self):
        """In the window to upload one, and only there."""
        page = self.get("samples_data").content.decode()
        [guide] = re.findall(r'<details[^>]*data-testid="columns-help">(.*?)</details>', page, re.S)
        self.assertIn("What do the columns mean?", guide)
        told = {column: words(what) for column, what in re.findall(r"<li><code>(.*?)</code>: (.*?)</li>", guide)}
        self.assertEqual({*told}, {*COLUMNS})
        self.assertTrue(all(told.values()))
        to_edit, to_read = guide.split("Only to read")
        self.assertIn("<code>country</code>", to_edit)
        self.assertIn("<code>taxonID</code>", to_read)

    def test_one_value_for_a_list_with_nothing_in_it(self):
        """Somebody else was first, or the address is an old one."""
        address = "?country=Sweden"
        self.assertRedirects(self.client.get(reverse("samples_edit_all") + address), reverse("samples") + address)
        self.assertRedirects(self.client.post(reverse("samples_edit_all") + address, {"field": "country", "value": "x"}), reverse("samples") + address)
        self.assertFalse(Load.objects.exists())


class UpdatesTests(LightPagesCase):
    def updates(self):
        html = self.get("samples_vial", 12).content.decode()
        return [words(line) for line in re.findall(r'<p class="whitespace-pre-line[^>]*>(<strong>.*?)</p>', html.split('data-testid="updates"')[1], re.S)]

    def edit(self, name, species):
        said = Sample.objects.get(pk=self.sample.pk).current
        editing.save_beetle(self.sample.pk, {"scientificName": (said.scientificName, name)}, self.superuser, name=names.typed_here(name))
        self.assertEqual(getattr(Sample.objects.get(pk=self.sample.pk).current.taxon, "scientific_name", None), species)

    def test_a_species_is_told_once_and_without_its_number(self):
        for name in ("Fictus major", "Fictus minor Doe, 1900", "Fictus major Roe, 1910"):
            self.edit(name, " ".join(name.split()[:2]))
        self.assertEqual(self.updates(), ["Species: Fictus minor Doe, 1900 Fictus major Roe, 1910", "Species: Fictus major Roe, 1910 Fictus minor Doe, 1900",
                                          "Species: Fictus minor Doe, 1900 Fictus major Roe, 1910"])

    def test_a_name_that_is_not_the_one_of_the_species(self):
        self.edit("Fictus unheardof", None)
        self.edit("Fictus major", "Fictus major")
        self.assertEqual(self.updates(), ["Species: empty Fictus major Roe, 1910", "Name as given: Fictus unheardof Fictus major",
                                          "Species: Fictus minor Doe, 1900 empty", "Name as given: Fictus minor Fictus unheardof"])

    def test_the_name_alone(self):
        self.edit("Fictus minor Doe, 1900", "Fictus minor")
        self.assertEqual(self.updates(), ["Name as given: Fictus minor Fictus minor Doe, 1900"])
        self.assertEqual(Vial.objects.count(), 1)
