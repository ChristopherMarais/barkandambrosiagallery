"""The labels for vials (labels.py): who may print them, which vials get one, what stands on it, and the code to scan."""
import re
from unittest import mock

import segno
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from beetlesgallery.beetles_app.areas import SAMPLES_BROWSE, SAMPLES_BULK, SAMPLES_DOWNLOAD, SAMPLES_EDIT, SAMPLES_LOAD, SAMPLES_NAMES, SAMPLES_PRIVATE
from beetlesgallery.beetles_app.testing import PageBehaviourCase

from . import editing, labels, shown
from .models import Download, Event, Load, Sample, Vial
from .test_add_table_pages import AddPageCase
from .test_light_pages import words
from .testing import make_sample, person

LABELS = reverse("samples_labels")
MM = 96 / 25.4   # a browser prints 96 of its pixels to an inch


def rows_of(page):
    """What people read on the labels: [[[the number, the lines under it] of each label in a row]]."""
    return [[[words(text) for text in re.findall(r"<(?:b|p)\b[^>]*>(.*?)</(?:b|p)>", cell, re.S)] for cell in re.findall(r"<td>.*?</td>", row, re.S)]
            for row in re.findall(r"<tr>.*?</tr>", page.content.decode(), re.S)]


def labels_of(page):
    return [label for row in rows_of(page) for label in row]


def numbers_of(page):
    return [int(number) for number, *_ in labels_of(page)]


def squares(code):
    """The dark squares of a code, as it is drawn: {(across, down)}. Each row is a line, 1 thick, with gaps in it."""
    found, x, y = set(), 0, 0
    for what, across, down in re.findall(r"([Mmh])(-?\d+)(?: ([\d.]+))?", re.search(r'<path[^>]* d="([^"]+)"', code)[1]):
        if what == "h":
            found |= {(x + step, y) for step in range(int(across))}
        x, y = x + int(across), y + int(float(down or 0))   # the first row is at 0.5, in the middle of it
    return found


def says(address):
    """The dark squares that a code with this text has to have."""
    return {(x, y) for y, row in enumerate(segno.make(address, error="L", mask=1, micro=False).matrix) for x, dark in enumerate(row) if dark}


class LabelsCase(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        self.ann = person("ann", SAMPLES_EDIT)
        self.client.force_login(self.ann)

    def get(self, **asked):
        page = self.client.get(LABELS, asked)
        self.assertEqual(page.status_code, 200, asked)
        return page

    def said(self, page):
        """The line under the title."""
        return words(re.search(r'<p class="page-intro" data-testid="labels-say">.*?</p>', page.content.decode(), re.S)[0])


class WhoMayTests(LabelsCase):
    def test_only_for_people_who_may_edit(self):
        make_sample(12)
        pages = (LABELS, f"{LABELS}?vial=12", f"{LABELS}?vial=99")
        self.client.logout()
        for page in pages:
            self.assertRedirectsToLogin(self.client.get(page))
        for user in (self.user, self.staff, *(person(f"with {key}", key) for key in (SAMPLES_BROWSE, SAMPLES_PRIVATE, SAMPLES_DOWNLOAD, SAMPLES_LOAD, SAMPLES_NAMES))):
            self.client.force_login(user)
            for page in pages:
                self.assertEqual(self.client.get(page).status_code, 403, (user, page))
        for user in (self.ann, person("bulk", SAMPLES_BULK), self.superuser):
            self.client.force_login(user)
            answer = self.client.get(LABELS)
            self.assertEqual((answer.status_code, numbers_of(answer)), (200, [12]), user)
            self.assertIn("no-store", answer["Cache-Control"])
        self.assertEqual(self.client.post(LABELS).status_code, 405)

    def test_the_ways_to_it_are_only_there_for_them(self):
        """Also before the switch day, when nothing can be added yet."""
        make_sample(12)
        pin = make_sample()
        for day in (editing.go_back, editing.start):
            day()
            for user, there in ((self.ann, True), (self.superuser, True), (person(f"insider {day.__name__}", SAMPLES_PRIVATE), False)):
                self.client.force_login(user)
                for page, button in ((reverse("samples_vial", args=[12]), "label"), (reverse("samples"), "labels")):
                    self.assertEqual(f'data-testid="{button}"' in self.client.get(page).content.decode(), there, (day, user, page))
                self.assertNotContains(self.client.get(reverse("samples_record", args=[pin.pk])), 'data-testid="label"')   # it has no number

    def test_it_is_no_download(self):
        """Nothing leaves the site as a file, and the lab notes are not on a label."""
        make_sample(12, labNotes="A lab note")
        self.assertNotContains(self.get(), "A lab note")
        self.assertFalse(Download.objects.exists())


class WhichVialsTests(LabelsCase):
    def test_one_vial(self):
        make_sample(12, public=False)   # who may edit samples sees the private ones too
        make_sample(13)
        page = self.get(vial="12")
        self.assertEqual((numbers_of(page), self.said(page)), ([12], "For vial 12."))
        self.assertContains(self.client.get(reverse("samples_vial", args=[12])), f'href="{LABELS}?vial=12"')

    def test_a_vial_without_a_beetle(self):
        """It keeps its number, and somebody can put one in."""
        sample = make_sample(12)
        Sample.objects.filter(pk=sample.pk).delete()
        self.assertEqual(numbers_of(self.get(vial="12")), [12])
        self.assertContains(self.client.get(reverse("samples_vial", args=[12])), f'href="{LABELS}?vial=12"')

    def test_no_such_vial(self):
        make_sample()
        make_sample()
        for number in ("5", "0", "x", "", "-1", "9" * 15, "9" * 30, "1; DROP", "\u0661"):
            self.assertEqual(self.client.get(LABELS, {"vial": number}).status_code, 404, number)

    def test_the_vials_that_the_list_finds(self):
        """Each of them once, in the order of their numbers, whatever the order of the list."""
        for number, country in ((30, "Norway"), (4, "Norway"), (100, "Norway"), (7, "Sweden")):
            make_sample(number, country=country, species="Fictus minor")
        for number in (4, 30):
            make_sample(number, species="Fictus major")
        self.assertEqual(numbers_of(self.get()), [4, 7, 30, 100])
        for asked in ({"country": "Norway"}, {"country": "Norway", "sort": "oldest"}, {"q": "norway"}):
            page = self.get(**asked)
            self.assertEqual((numbers_of(page), self.said(page)), ([4, 30, 100], "3 vials of this list."), asked)
        self.assertEqual(self.said(self.get(q="sweden")), "1 vial of this list.")
        page = self.client.get(reverse("samples"), {"country": "Norway", "q": "fictus minor", "page": "2"})
        self.assertContains(page, f'href="{LABELS}?country=Norway&amp;q=fictus+minor"')

    def test_samples_that_are_not_in_a_vial(self):
        make_sample(12, country="Norway")
        make_sample(country="Norway")
        self.assertEqual(self.said(self.get()), "1 vial of this list. 1 sample is not in a vial and gets no label.")
        make_sample(country="Sweden")
        page = self.get()
        self.assertEqual((numbers_of(page), self.said(page)), ([12], "1 vial of this list. 2 samples are not in a vial and get no label."))
        page = self.get(country="Sweden")
        self.assertEqual((rows_of(page), self.said(page)), ([], "0 vials of this list. 1 sample is not in a vial and gets no label."))
        for name, there in (("labels-none", True), ("print", False), ("sizes", False)):
            self.assertEqual(f'data-testid="{name}"' in page.content.decode(), there, name)
        self.assertNotContains(self.client.get(reverse("samples"), {"country": "Sweden"}), 'data-testid="labels"')   # no button that leads to nothing

    def test_removed_samples(self):
        """They count as in the list: they are only there for who asks for them."""
        make_sample(12)
        gone = make_sample(13)
        editing.remove(gone.pk, "Lost", self.superuser)
        self.assertEqual(numbers_of(self.get()), [12])
        self.assertEqual(numbers_of(self.get(removed="1")), [13])

    def test_a_day_that_nobody_can_read(self):
        """The list says what is wrong with it. Labels without that filter would be for everything."""
        make_sample(12)
        answer = self.client.get(LABELS, {"from": "30 Feb 2017", "country": "Norway"})
        self.assertRedirects(answer, f"{reverse('samples')}?from=30+Feb+2017&country=Norway")


class TableTests(AddPageCase):
    def test_from_a_table_with_new_samples(self):
        """It asks to write the new numbers on the vials. This is the other way to do it."""
        make_sample(40)
        page = self.add(",Fictus minor,1,,Freedonia,Old Mill,14 Jun 2017,", ",Fictus major,2,,Freedonia,Old Mill,14 Jun 2017,", "pin,Fictus minor,1,,Freedonia,,,")
        self.assertNotContains(page, 'data-testid="labels"')   # not saved yet
        page = self.press("save")
        address = f"{LABELS}?table={Load.objects.get().pk}"
        self.assertContains(page, f'href="{address}"')
        sheet = self.client.get(address)
        self.assertEqual(labels_of(sheet), [["41", "Freedonia, Old Mill", "14 Jun 2017"], ["42", "Freedonia, Old Mill", "14 Jun 2017"]])
        self.assertNotContains(self.press("undo"), 'data-testid="labels"')

    def test_from_one_without_a_vial(self):
        self.add("pin,Fictus minor,1,,Freedonia,,,")
        self.assertNotContains(self.press("save"), 'data-testid="labels"')


class SheetTests(LabelsCase):
    def test_pages(self):
        for number in range(1, 8):
            make_sample(number, country="Norway")
        with mock.patch.dict(labels.MOST, {"small": 6}):
            first, last = self.get(country="Norway"), self.get(country="Norway", page="2")
            self.assertEqual((numbers_of(first), self.said(first)), ([1, 2, 3, 4, 5, 6], "Vials 1 to 6 of 7 in this list."))
            self.assertEqual((numbers_of(last), self.said(last)), ([7], "Vials 7 to 7 of 7 in this list."))
            self.assertContains(first, 'href="?country=Norway&amp;page=2#labels"')
            self.assertEqual(numbers_of(self.get(copies="2")), [1, 1, 2, 2, 3, 3])   # no more labels on a page than before
            self.assertEqual(numbers_of(self.get(copies="2", page="3")), [7, 7])
        self.assertEqual(numbers_of(self.get()), [1, 2, 3, 4, 5, 6, 7])

    def test_copies_and_size(self):
        """They stay in the address. What is not offered counts as nothing."""
        for number in range(1, 8):
            make_sample(number, country="Norway")
        self.assertEqual([len(row) for row in rows_of(self.get())], [6, 1])
        self.assertEqual([len(row) for row in rows_of(self.get(size="large"))], [4, 3])
        self.assertEqual(numbers_of(self.get(copies="3")), [number for number in range(1, 8) for _ in range(3)])
        for odd in ("0", "4", "-1", "x", "", "99999999"):
            self.assertEqual([len(row) for row in rows_of(self.get(copies=odd, size=odd))], [6, 1], odd)
        page = self.get(country="Norway", size="large", copies="2", page="1")
        self.assertContains(page, '<table class="labels labels-large"')
        for choice in ("Large", "2"):
            self.assertRegex(page.content.decode(), rf'<a href="[^"]*" aria-current="page"[^>]*>{choice}</a>')
        for address in ("?country=Norway&amp;size=small&amp;copies=2", "?country=Norway&amp;size=large&amp;copies=3"):   # from the first page again
            self.assertContains(page, f'href="{address}"')
        self.assertContains(page, f'href="{reverse("samples")}?country=Norway"')

    def test_as_many_queries_for_many_vials_as_for_few(self):
        def queries():
            with CaptureQueriesContext(connection) as asked:
                self.get()
            return len(asked)
        make_sample(1, country="Norway", recordedBy="Doe, Jane")
        make_sample(2)
        self.get()   # the first page after signing in asks for more
        before = queries()
        for number in range(3, 21):
            make_sample(number, country=f"Country {number}", project=f"Project {number}")
        self.assertEqual((queries(), len(numbers_of(self.get()))), (before, 20))


class LabelTests(LabelsCase):
    def label(self, **fields):
        make_sample(12, **fields)
        [label] = labels_of(self.get(vial="12"))
        return label

    def test_what_stands_on_it(self):
        """The number, the place, the day and the collector. Not the species: that can become another one."""
        self.assertEqual(self.label(species="Fictus minor", country="Freedonia", stateProvince="Sylvania", locality="Old Mill", eventDate="2017-06-14", recordedBy="Doe, Jane"),
                         ["12", "Freedonia, Sylvania, Old Mill", "14 Jun 2017", "Doe, Jane"])

    def test_a_long_place_keeps_its_country(self):
        """That comes first, and what does not fit is cut off at the end. The county only helps when there is no place."""
        for fields, said in (({"locality": "Old Mill", "county": "Trentino"}, "Freedonia, Sylvania, Old Mill"), ({"county": "Trentino"}, "Freedonia, Sylvania, Trentino"),
                             ({"stateProvince": "Freedonia", "locality": "Old Mill"}, "Freedonia, Old Mill"),
                             ({"country": "United States", "locality": "Old Mill"}, "USA, Sylvania, Old Mill")):
            event = Event(**{"country": "Freedonia", "stateProvince": "Sylvania"} | fields)
            self.assertEqual(labels.place_on_label(event), said)

    def test_nothing_is_known(self):
        self.assertEqual(self.label(), ["12"])

    def test_signs_in_a_text(self):
        make_sample(12, country="<script>alert(1)</script>", locality='Old "Mill" & <b>more</b>', recordedBy="<img src=x onerror=alert(1)>")
        page = self.get()
        for text in ("&lt;script&gt;alert(1)&lt;/script&gt;", "&lt;b&gt;more&lt;/b&gt;", "&lt;img src=x onerror=alert(1)&gt;"):
            self.assertContains(page, text)
        for text in ("<script>alert(1)", "<b>more", "<img src=x"):
            self.assertNotContains(page, text)

    def test_a_day_is_short(self):
        """People can type it like this in the forms too."""
        for when, said in (("2017-06-14/2017-06-28", "14-28 Jun 2017"), ("2017-06-28/2017-07-14", "28 Jun-14 Jul 2017"), ("2017-06/2017-08", "June-August 2017"),
                           ("2017-12-20/2018-01-03", "20 Dec 2017 to 3 Jan 2018"), ("2017-06/2017-07-14", "June 2017 to 14 Jul 2017"), ("2017/2018", "2017 to 2018"),
                           ("2017-06-14", "14 Jun 2017"), ("from rain to rain", "from rain to rain"), ("", "")):
            self.assertEqual(labels.day_on_label(when), said)
            if "-" in said:
                self.assertEqual(shown.read_day(said), when)

    def test_the_lines_of_a_label(self):
        """No more of them than fit: the place gets those that the day and the collector leave. A day stays in one line."""
        vial = make_sample(12, locality="Old Mill").vial
        for day, who, lines in (("2017-06-14", "Doe, Jane", 3), ("2017-06-14/2017-06-28", "Doe, Jane", 3), ("2017-06-28/2017-07-14", "Doe, Jane", 2), ("2017-06-28/2018-07-14", "", 3), ("2017", "", 4), ("", "Doe, Jane", 4), ("", "", 5)):
            vial.event.eventDate, vial.event.recordedBy = day, who
            small, large = (labels.label_for(vial, size) for size in ("small", "large"))
            self.assertEqual((small["lines"], large["lines"]), (lines, lines + 1), (day, who))
        for day, when in (("2017-06-14/2017-06-28", "14-28\u00a0Jun\u00a02017"), ("2017-12-20/2018-01-03", "20\u00a0Dec\u00a02017 to 3\u00a0Jan\u00a02018"),
                          ("after the rain in spring", "after the rain in spring")):
            vial.event.eventDate = day
            self.assertEqual(labels.label_for(vial, "small")["when"], when)

    def test_the_sizes(self):
        """One cut goes through a whole row, all of them fit on the paper, and a phone needs at least 2 empty squares around the code."""
        make_sample(12)
        css = re.search(r"<style>\s*(@page {[^}]*}.*?)</style>", self.get().content.decode(), re.S)[1]
        self.assertTrue(css.startswith("@page { margin: 10mm }"))   # and no size of the paper: it is Letter or A4
        for size, rule, across, mm in (("small", ".labels", 6, (30, 13)), ("large", ".labels-large", 4, (47, 23))):
            wide, high, code, left, top, gap = (int(re.search(rf"\{rule} {{[^}}]*--{name}: (\d+)px", css)[1]) for name in ("wide", "high", "code", "left", "top", "gap"))
            with self.subTest(size=size):
                self.assertEqual((round(wide / MM), round(high / MM)), mm)   # as the page says
                self.assertEqual(labels.ACROSS[size], across)
                self.assertLess(across * wide, (210 - 20) * MM)
                for room in (left, top, gap, high - top - code):
                    self.assertGreaterEqual(room, 2 * code / 25)
                sheet = across * int((279.4 - 20) * MM / high)
                self.assertEqual(labels.MOST[size] % sheet, 0)   # of Letter: no page of the site ends with a sheet that is half empty
                self.assertEqual([labels.MOST[size] % int(copies) for copies in labels.COPIES], [0, 0, 0])


class CodeTests(LabelsCase):
    def test_the_code_says_the_address_of_its_vial(self):
        """As the page draws it, compared square by square."""
        for number in (7, 12345):
            make_sample(number)
        codes = [code for code in re.findall(r"<svg.*?</svg>", self.get().content.decode().split('<table class="labels')[1], re.S) if "<path" in code]
        self.assertEqual([squares(code) for code in codes], [says(f"HTTPS://BARKANDAMBROSIAGALLERY.ORG/V/{number}") for number in (7, 12345)])

    def test_the_longest_number_that_there_can_be(self):
        """Its code has 25 squares across like all others. One letter more, and there are 29: smaller ones, that a phone reads less well."""
        longest = Vial._meta.get_field("number").validators[-1].limit_value
        self.assertEqual(len(labels.address_on_label(longest)), 47)
        for number in (1, longest):
            code = labels.code_for(number)
            self.assertIn('viewBox="0 0 25 25"', code)
            self.assertEqual(squares(code), says(f"HTTPS://BARKANDAMBROSIAGALLERY.ORG/V/{number}"))

    def test_only_this_page_needs_the_library(self):
        """So no web process loads it before somebody prints labels."""
        self.assertFalse(hasattr(labels, "segno"))
