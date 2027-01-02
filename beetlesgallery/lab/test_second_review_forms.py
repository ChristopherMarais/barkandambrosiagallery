"""What a second look at Samples found, about tables, forms and pages: all mistakes at once, plain words, and the way back to the list."""
import re
from pathlib import Path

from django.conf import settings
from django.core.exceptions import ValidationError
from django.forms import IntegerField
from django.urls import reverse

from . import editing, forms
from .models import Load, Sample
from .test_add_tables import AddCase
from .test_edit_pages import BEETLE, VIAL
from .test_edit_tables import MAJOR, MINOR, TableCase
from .test_move_pages import MOVE, MovePageCase
from .test_table_pages import TablePageCase
from .testing import make_sample

HALF = "The longitude is missing. The two belong together."
NOT_PUBLIC = "Write yes, no, or from which day on: “from 14 Jun 2030”."
NO_DAY, NO_NUMBER = "There is no such day.", "Write a whole number here. “About” can go in the remarks."


class AllMistakesTests(TableCase):
    """Who corrects a table wants to hear all that is wrong with it, and not the next mistake after each upload."""

    def mistakes(self, data):
        """{the column: what is wrong} of a table that cannot be saved."""
        load = self.check(data)
        self.assertEqual((load.state, load.problem), (Load.State.FAILED, "Please correct the table, and upload it again."), load.report)
        return {column.split(" (")[0]: why for column, _, why in self.remarks(load, "errors")}, [column.split(" (")[0] for column, *_ in self.remarks(load, "look_at")]

    def test_in_one_vial(self):
        sample = make_sample(12, species=MINOR)
        self.assertEqual(self.mistakes(f"catalogNumber,decimalLatitude,decimalLongitude,public,eventDate,individualCount,country\n{sample.pk},29.65,,maybe,31 Feb 2020,lots,Brazl"), (
            {"Latitude": HALF, "Public": NOT_PUBLIC, "Collected on": NO_DAY, "Number of beetles": NO_NUMBER}, ["Country"]))

    def test_in_a_row_about_nothing_that_is_here(self):
        """Its other mistakes are wrong for every sample. But the other half of a place can be here, and so can the beetle's vial."""
        make_sample(12)
        self.assertEqual(self.mistakes("catalogNumber,vialNumber,decimalLatitude,decimalLongitude,public,eventDate,individualCount,sex,country\n"
                                       "999999,12,29.65,,maybe,31 Feb 2020,lots,#N/A,Brazl"), (
            {"Record number": "There is no record with this number.", "Public": NOT_PUBLIC, "Collected on": NO_DAY, "Number of beetles": NO_NUMBER,
             "Sex": "This is an error of Excel. Write the value, or leave the cell empty."}, ["Country"]))
        self.assertEqual(self.mistakes("vialNumber,decimalLatitude,decimalLongitude\n13,129,1\n14,29.65,"), (
            {"Vial number": "There is no vial with this number.", "Latitude": "The latitude comes first."}, []))

    def test_when_it_was_downloaded(self):
        sample = make_sample(12, country="Norway")
        self.assertEqual(self.mistakes(f"catalogNumber,country,eventDate,downloadedOn\n{sample.pk},Norway,,yesterday\n{sample.pk},,31 Feb 2020,yesterday"), (
            {"Downloaded on": "This is not a day with a time. Write it like 2026-12-28 14:05.", "Collected on": NO_DAY}, []))


class AllMistakesOfNewOnesTests(AddCase):
    HEADINGS = "vialNumber,scientificName,decimalLatitude,decimalLongitude,public,eventDate,individualCount"

    def test_in_one_vial(self):
        wrong = self.wrong(f",{MINOR},29.65,,maybe,31 Feb 2020,lots", headings=self.HEADINGS)
        self.assertEqual({column: why for column, _, why, _ in wrong}, {"Latitude": HALF, "Public": NOT_PUBLIC, "Collected on": NO_DAY, "Number of beetles": NO_NUMBER})

    def test_in_one_that_is_here(self):
        make_sample(12, species=MAJOR, eventDate="2017", country="Freedonia")
        wrong = self.wrong(f"12,{MINOR},29.65,,maybe,2018,lots,Freedonia", headings=f"{self.HEADINGS},country")
        self.assertEqual({column: why.partition(",")[0] for column, _, why, _ in wrong}, {
            "Latitude": HALF, "Public": NOT_PUBLIC.partition(",")[0], "Collected on": "This vial is here already", "Number of beetles": NO_NUMBER})

    def test_in_a_row_with_a_record_number(self):
        wrong = self.wrong(f",{MINOR},,,,31 Feb 2020,lots,7", headings=f"{self.HEADINGS},catalogNumber")
        self.assertEqual([column for column, *_ in wrong], ["Record number", "Collected on", "Number of beetles"])


class NumberTests(MovePageCase):
    """Django's own "Ensure this value is less than or equal to 9000" is no language that people speak."""

    def test_every_number_says_what_it_can_be(self):
        Sample.objects.filter(pk=1).update(individualCount=4)
        numbers = {}
        for name in (VIAL, BEETLE, MOVE):
            numbers |= {(name, field): its for field, its in self.open(name, self.one).fields.items() if isinstance(its, IntegerField)}
        self.assertEqual({field for _, field in numbers}, {"minimumElevationInMeters", "maximumElevationInMeters", "coordinateUncertaintyInMeters", "number", "individualCount"})
        for name, field in numbers.items():
            for text in ("-9999999999", "9999999999"):
                with self.assertRaises(ValidationError) as wrong:
                    field.clean(text)
                self.assertRegex(wrong.exception.messages[0], r"^(Write a number from -?\d+ to \d[\d\u202f]*\.|At least 1, or empty .+|There are 4 in all\.)$", name)

    def test_on_the_page(self):
        for name, field, text, said in (
                (VIAL, "minimumElevationInMeters", "9001", "Write a number from -500 to 9\u202f000."), (VIAL, "number", "0", "Write a number from 1 to 9\u202f999\u202f999."),
                (VIAL, "coordinateUncertaintyInMeters", "-1", "Write a number from 0 to 9\u202f999\u202f999."),
                (BEETLE, "individualCount", "0", forms.NOT_A_COUNT["min_value"]), (BEETLE, "individualCount", "99999999", "Write a number from 1 to 9\u202f999\u202f999.")):
            self.open(name, self.one)
            self.send(**{field: text})
            self.assertEqual(self.problems(), {field: said})


class AllOfThemTests(MovePageCase):
    """"Some of them", and then the number of all of them: that is no mistake."""

    def setUp(self):
        super().setUp()
        Sample.objects.filter(pk=1).update(individualCount=3, sex="2 f, 1 m")

    def some(self, sample=None, **typed):
        self.open(MOVE, sample or self.one)
        self.send(which="some", **typed)

    def test_all_go(self):
        for sex, said in (("", "8"), ("2 f, 1 m", "9"), ("1m 2f", "10")):
            self.some(individualCount="3", sex=sex, numbered="next")
            self.assertSaved(f"Moved to vial {said}. Write this number on it.")
        self.assertEqual([*Sample.objects.order_by("pk").values_list("pk", "individualCount", "sex")], [(1, 3, "2 f, 1 m"), (2, None, ""), (3, None, "")])   # no new one
        self.assertRedirects(self.page, reverse("samples_vial", args=[10]))

    def test_but_not_with_another_sex(self):
        self.some(individualCount="3", sex="3 f", numbered="next")
        self.assertEqual(self.problems(), {"sex": "Which ones? There are 2 f, 1 m."})
        self.assertEqual(Sample.objects.get(pk=1).vial, self.one.vial)

    def test_not_more_than_all(self):
        for many, said in (("4", "There are 3 in all."), ("0", "Write a number from 1 to 3."), ("", "Type how many.")):
            self.some(individualCount=many, numbered="next")
            self.assertEqual(self.problems(), {"individualCount": said})

    def test_on_one_pin_already(self):
        """As with "All 2": together they stay where they are."""
        card = make_sample(individualCount=2)
        self.some(card, individualCount="2", numbered="none")
        self.assertEqual(self.problems(), {"numbered": "It is not in a vial now."})


class WrongFileTests(TablePageCase):
    def test_a_window_for_tables_only_speaks_of_tables(self):
        """Who may edit many samples can have no idea what a copy of the lab's database is, and may not load one."""
        editing.start(self.superuser)
        page = self.client.get(reverse("samples_data")).content.decode()
        for window in ("add-many", "edit-many"):
            form = re.search(rf'<form id="form-{window}".*?</form>', page, re.S)[0]
            answer = self.upload(b"\x89PNG\r\n\0\0", "catches.xlsx", **dict(re.findall(r'<input type="hidden" name="(\w+)" value="(yes)">', form)))
            self.assertEqual((answer.status_code, answer.json()["error"]), (400, "This kind of file cannot be read here. Choose a table (.xlsx or .csv)."), window)
        self.assertFalse(Load.objects.exists())


class PageTests(MovePageCase):
    def test_back_to_the_list(self):
        """The link leads to all samples, and a script makes it the list that somebody came from. An address in the address is not looked at."""
        page = self.client.get(reverse("samples_vial", args=[5]), {"next": "https://example.org/", "back": "//example.org"})
        self.assertRegex(page.content.decode(), r'<a href="/samples/"[^>]*>&larr; All samples</a>\s*<script>')
        self.assertContains(page, "link.search = asked")   # only what comes after the "?" is another one then
        self.assertNotContains(page, "example.org")

    def test_a_browser_does_not_put_old_words_back(self):
        """After Back they would be in the box, but not in the list."""
        self.assertRegex(self.seen(self.ann, "samples").content.decode(), r'<form [^>]*id="sample-search"[^>]* autocomplete="off"')

    def test_a_message_is_as_wide_as_its_page(self):
        self.client.post(reverse("samples_remove", args=[1]), {"why": "Lost"})
        self.assertContains(self.client.get(reverse("samples_vial", args=[5])), '<div class="mb-6 space-y-2 max-w-4xl">')
        self.client.post(reverse("samples_put_back", args=[1]))
        self.assertContains(self.client.get(reverse("samples")), '<div class="mb-6 space-y-2">')   # the list is wide
        for page in (Path(settings.BASE_DIR) / "beetlesgallery/templates/lab").glob("*.html"):
            said = page.read_text(encoding="utf-8")
            self.assertEqual("{% block messages_class %} max-w-4xl{% endblock %}" in said, bool(re.search(r"<section [^>]*max-w-4xl", said)), page.name)

    def test_the_taxonomy_browser_once(self):
        """What there is about the species in the box comes while somebody types. So it is the page that leaves the second one out."""
        self.open(BEETLE, self.one)
        self.assertContains(self.page, '[data-about]:has(a[href^="/taxonomy/"])')

    def test_a_finger_can_clear_the_search(self):
        self.assertContains(self.seen(self.ann, "samples", q="nothing at all"), 'class="btn-secondary hit-area">Clear the search</a>')
