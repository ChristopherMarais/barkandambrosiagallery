"""Reading the list of samples: what a search means, what the filters say, and who is offered what."""
import html
import re
from datetime import timedelta

from django.urls import reverse
from django.utils import timezone

from beetlesgallery.beetles_app.areas import LABELS, SAMPLES_DOWNLOAD, SAMPLES_EDIT, SAMPLES_PRIVATE

from . import browse, editing
from .locking import unlocked
from .models import SwitchDay, Update, Vial
from .test_browse import BrowseCase
from .test_links import words
from .testing import make_sample, person


def said(page):
    return " ".join(html.unescape(words(page.content.decode())).split())


def without_tokens(page):
    return re.sub(r'(csrfmiddlewaretoken" value=|nonce=|csrf-token" content=)"[^"]*"', "", page.content.decode())


class ReaderTests(BrowseCase):
    def test_who_sees_only_public_samples_is_told(self):
        make_sample(id=1, vial=10)
        line = f"You see the samples that are public. For the others, ask an administrator for “{LABELS[SAMPLES_PRIVATE]}”."
        self.assertIn(line, said(self.get(self.browser)))
        self.assertNotIn(line, said(self.get(self.insider)))
        before = without_tokens(self.get(self.browser))
        make_sample(id=2, vial=20, public=False)
        self.assertEqual(without_tokens(self.get(self.browser)), before)

    def test_what_is_only_for_others_is_as_if_nobody_asked_for_it(self):
        make_sample(id=1, vial=10)
        make_sample(id=2, vial=20)
        for query in ({"private": "1"}, {"private": "later"}, {"removed": "1"}, {"mine": "1"}):
            page = self.get(self.browser, **query)
            self.assertEqual([line["sample"].pk for line in page.context["lines"]], [2, 1], query)
            self.assertEqual(page.context["chips"], [], query)

    def test_each_row_says_how_many_of_which_sex(self):
        make_sample(id=1, vial=10, individualCount=3, sex="2 f, 1 m")
        make_sample(id=2, vial=10, individualCount=1)
        make_sample(id=3, vial=10, sex="m")
        make_sample(id=4, vial=10, individualCount=1200)
        make_sample(id=5, vial=10, individualCount=0)   # nobody counted them
        page = self.get(self.browser, sort="oldest")
        self.assertEqual([line["how_many"].replace("\u202f", " ") for line in page.context["lines"]],
                         ["3 beetles, 2 f, 1 m", "1 beetle", "m", "1 200 beetles", ""])
        for text in ("3 beetles, 2 f, 1 m", "1 beetle", "Not identified m"):
            self.assertIn(text, said(page))


class DayTests(BrowseCase):
    def setUp(self):
        super().setUp()
        make_sample(id=1, vial=1, locality="Mill", eventDate="2017-06-07")
        make_sample(id=2, vial=2, locality="Mill", eventDate="2017-06-02/2017-06-14")
        make_sample(id=3, vial=3, locality="Mill", eventDate="2017-07-06")
        make_sample(id=4, vial=4, locality="Mill", eventDate="2016-06-07", fieldNumber="Jun 7 2017 A")
        make_sample(id=5, vial=5, locality="Ford", eventDate="2017-06-07")

    def test_a_day_is_looked_for_among_the_days_of_collecting(self):
        for text in ("7 Jun 2017", "June 7, 2017", "7.vi.2017", "2017-06-07", "6/7/2017 mill 2017-06-07"):
            found = set(self.found(q=text))
            self.assertNotIn(4, found, text)
        self.assertEqual(set(self.found(q="7 Jun 2017")), {1, 2, 5})
        self.assertEqual(set(self.found(q="mill 7 Jun 2017")), {1, 2})
        self.assertEqual(set(self.found(q="7 Jun 2017 ford")), {5})
        self.assertEqual(set(self.found(q="2017-06-14")), {2})
        self.assertEqual(set(self.found(q="6/14/2017")), {2})
        self.assertEqual(set(self.found(q="June 2017 mill")), {1, 2})

    def test_a_day_that_is_not_known_as_exactly_is_no_answer(self):
        """Any day of 2017 would find all the samples that are only known to be from 2017."""
        for number, when in enumerate(("2017", "2017-06", "2017-05/2017-08", "2016/2018", "2016-12-30/2017-07-01"), 10):
            make_sample(id=number, vial=number, eventDate=when)
        self.assertEqual(set(self.found(q="7 Jun 2017")), {1, 2, 5, 14})
        self.assertEqual(set(self.found(q="5-9 Jun 2017")), {1, 2, 5, 14})
        self.assertEqual(set(self.found(q="June 2017")), {1, 2, 5, 11, 12, 14})
        self.assertEqual(set(self.found(q="2016-2018")), {1, 2, 3, 4, 5, 10, 11, 12, 13, 14})
        self.assertEqual(set(self.found(**{"from": "7 Jun 2017", "until": "7 Jun 2017"})), {1, 2, 5, 10, 11, 12, 13, 14})   # what it can be

    def test_a_day_in_a_text_is_found_the_way_it_is_typed(self):
        make_sample(id=6, vial=6, occurrenceRemarks="photo on 3-Mar-2015, sent on")
        make_sample(id=7, vial=7, labNotes="mailed 4-Mar-2015")
        self.assertEqual(self.found(q="Jun 7 2017 A"), [4])
        self.assertEqual(self.found(q="photo 3-Mar-2015"), [6])
        self.assertEqual(self.found(q="3 Mar 2015"), [])
        self.assertEqual(self.found(self.insider, q="4-Mar-2015"), [7])
        self.assertEqual(self.found(q="4-Mar-2015"), [])   # the lab notes are not for everybody

    def test_a_year_and_more_than_one_time(self):
        make_sample(id=6, vial=6, locality="Mill", eventDate="2015/2017")
        self.assertEqual(set(self.found(q="mill 2016")), {4, 6})
        self.assertEqual(set(self.found(q="2015 mill 2016")), {6})
        self.assertEqual(set(self.found(q="2017-06-07 14 Jun 2017")), {2})

    def test_a_number_that_can_be_a_year(self):
        """It is looked for as a number, and the samples of that year are one click away."""
        make_sample(id=6, vial=2017, eventDate="1999")
        make_sample(id=7, vial=7, eventDate="2001", public=False)
        page = self.get(self.browser, q="2017")
        self.assertEqual([line["sample"].pk for line in page.context["lines"]], [6])
        self.assertContains(page, '<a href="?from=2017&amp;until=2017"')
        self.assertIn("Samples collected in 2017", said(page))
        self.assertEqual(set(self.found(**{"from": "2017", "until": "2017"})), {1, 2, 3, 5})
        for text in ("2018", "vial 2017", "7", "7 Jun 2017", "mill 2017", "2001"):   # from 2001 there is only a private one
            self.assertNotContains(self.get(self.browser, q=text), "as-a-year")
        self.assertContains(self.get(self.insider, q="2001"), "as-a-year")

    def test_commas_between_the_words(self):
        """The way a place, a person and a day are on the page."""
        for text in ("Mill, 7 Jun 2017", "Mill , 7 Jun 2017,", "7 Jun 2017, Mill;", "mill; June 7, 2017 ;"):
            self.assertEqual(set(self.found(q=text)), {1, 2}, text)

    def test_both_days_when_it_can_be_two(self):
        page = self.get(self.browser, q="6/7/2017")
        self.assertIn("6/7/2017 can be 7 Jun 2017 or 6 Jul 2017. This looks for both.", said(page))
        self.assertEqual({line["sample"].pk for line in page.context["lines"]}, {1, 2, 3, 5})
        self.assertNotContains(self.get(self.browser, q="7 Jun 2017"), "looks for both")

    def test_a_name_that_ends_like_a_month(self):
        """"Mar 2019" can be March, and the end of a place with the year."""
        for number, (place, who, when) in enumerate((("Costa del Mar", "", "2019-01-10"), ("Plot V", "", "2019-02-10"), ("Mill", "Berg, Jan", "2018-07"),
                                                     ("Mill", "Vega, V.", "2016-08-20"), ("Mill", "Berg, Bo", "2018-01-15"), ("Mill", "Berg, Bo", "2018-07")), 11):
            make_sample(id=number, vial=number, locality=place, recordedBy=who, eventDate=when)
        for text, there in (("Costa del Mar 2019", {11}), ("costa del mar, 2019", {11}), ("Plot V 2019", {12}), ("Berg, Jan 2018", {13, 15}), ("berg jan 2018", {13, 15}),
                            ("Vega, V. 2016", {14}), ("Jan 2018", {15}), ("Mill Jan 2018", {15}), ("Costa del Mar 2018", set()), ("Costa, Mar 2019", set()), ("Mar 2019 costa del", set())):
            self.assertEqual(set(self.found(q=text)), there, text)

    def test_a_number_before_a_month(self):
        """Nobody writes a comma after the 3 of 3 May."""
        make_sample(id=11, vial=11, locality="Plot 3", eventDate="2018-05-20")
        make_sample(id=12, vial=12, locality="Mill", eventDate="2018-05-03")
        for text, there in (("Plot 3, May 2018", {11}), ("Plot 3, 20 May 2018", {11}), ("Mill, 3 May 2018", {12}), ("Mill, May 3, 2018", {12}), ("Mill 3 May, 2018", {12})):
            self.assertEqual(set(self.found(q=text)), there, text)

    def test_the_filters_read_days_like_the_forms(self):
        for said_as in ("14 Jun 2017", "14.vi.2017", "2017-06-14", "June 14, 2017"):
            self.assertEqual(set(self.found(**{"from": said_as, "until": said_as})), {2}, said_as)
            self.assertContains(self.get(self.browser, **{"from": said_as}), "Collected from: 14 Jun 2017</span>")
        self.assertContains(self.get(self.browser), 'placeholder="14 Jun 2019"')

    def test_a_day_that_cannot_be_read_gives_no_list(self):
        make_sample(id=9, vial=9, gone_since="2026-01-01T00:00:00Z")
        for typed, why in (("31 Jun 2017", "There is no such day."), ("6/7/2017", "This can be more than one day. Write 7 Jun 2017 or 6 Jul 2017."),
                           ("7-Jun-17", "Write the whole year."), ("last year", "Write it like 14 Jun 2019.")):
            self.assertFalse(self.get(self.insider, **{"until": typed}).context["among_removed"])   # nor one of the removed ones
            page = self.get(self.browser, **{"until": typed})
            self.assertEqual(page.context["lines"], [])
            self.assertIn(f"Collected until: {why}", said(page))
            for word in ('data-testid="sample-list"', 'data-testid="samples-found"', 'data-testid="samples-none"', "Download"):
                self.assertNotContains(page, word)
        for text, line in (("999", "no-vial"), ("2017", "as-a-year"), ("6/7/2017", "day-note")):   # these are about a list
            self.assertContains(self.get(self.browser, q=text), line)
            self.assertNotContains(self.get(self.browser, q=text, until="last year"), line)

    def test_nor_a_file(self):
        boss = person("taker", SAMPLES_DOWNLOAD)
        self.client.force_login(boss)
        answer = self.client.get(reverse("samples_table"), {"from": "31 Jun 2017"})
        self.assertEqual(answer.status_code, 302)
        self.assertEqual(answer["Location"], f"{reverse('samples')}?from=31+Jun+2017")
        self.assertEqual(self.client.get(reverse("samples_table"), {"from": "2017"}).status_code, 200)


class TextTests(BrowseCase):
    def test_remarks_and_field_notes_are_searched(self):
        make_sample(id=1, vial=1, occurrenceRemarks="infected log")
        make_sample(id=2, vial=2, identificationRemarks="odd elytra")
        make_sample(id=3, vial=3, fieldNotes="burnt stand")
        for text, expected in (("infected log", [1]), ("elytra", [2]), ("burnt", [3])):
            self.assertEqual(self.found(q=text), expected)


class NumberTests(BrowseCase):
    def test_a_number_that_is_no_vial(self):
        make_sample(id=500, vial=10)
        make_sample(id=501)
        for user, start in ((self.browser, "No public vial has this number."), (self.insider, "There is no vial 500.")):
            self.assertIn(f"{start} Record 500 is in vial 10.", said(self.get(user, q="500")))
        self.assertIn("No public vial has this number. Record 501 is not in a vial.", said(self.get(self.browser, q="501")))
        for text in ("vial 999", "vial 500", "9" * 12):   # who says "vial" does not mean a record
            page = said(self.get(self.browser, q=text))
            self.assertIn("No public vial has this number.", page)
            self.assertNotIn("Record 500", page)
        for text in ("10", "uffe 500", "freedonia", "9" * 30):
            self.assertNotIn("vial has this number", said(self.get(self.browser, q=text)), text)

    def test_the_same_whether_or_not_there_is_a_private_one(self):
        make_sample(id=500, vial=10)
        before = [without_tokens(self.get(self.browser, q=number)) for number in ("500", "600", "700")]
        make_sample(id=600, vial=700, public=False)
        make_sample(id=601, vial=600, public=False)
        self.assertEqual([without_tokens(self.get(self.browser, q=number)) for number in ("500", "600", "700")], before)

    def test_who_sees_private_samples_hears_of_an_empty_vial(self):
        make_sample(id=1, vial=10, gone_since="2026-01-01T00:00:00Z")
        Vial.objects.create(number=11, event=Vial.objects.get().event)
        for number, told in ((10, "Everything in vial 10 was removed."), (11, "Vial 11 is empty now.")):
            page = self.get(self.insider, q=str(number))
            self.assertIn(told, said(page))
            self.assertContains(page, f'href="{reverse("samples_vial", args=[number])}"')
            self.assertIn("No public vial has this number.", said(self.get(self.browser, q=str(number))))


class PublicFilterTests(BrowseCase):
    def setUp(self):
        super().setUp()
        make_sample(id=1, vial=1)
        make_sample(id=2, vial=2, public=False)
        make_sample(id=3, vial=3, public=False)
        Vial.objects.filter(number=3).update(public_from=timezone.now().date() + timedelta(days=30))

    def test_the_two_kinds_of_not_public(self):
        self.assertEqual(self.found(self.insider, private="1"), [3, 2])
        self.assertEqual(self.found(self.insider, private="later"), [3])
        self.assertEqual(self.found(self.browser, private="later"), [1])
        page = self.get(self.insider, private="later")
        self.assertContains(page, '<option value="later" selected>Not public yet, from a later day</option>')
        self.assertContains(page, "Public: Not public yet, from a later day</span>")
        self.assertNotContains(self.get(self.browser), 'name="private"')


class MineTests(BrowseCase):
    def setUp(self):
        super().setUp()
        SwitchDay.objects.create()
        self.editor = person("editor", SAMPLES_EDIT)
        for number in (1, 2, 3):
            make_sample(id=number, vial=number)
        self.other = person("other", SAMPLES_EDIT)

    def test_only_what_i_entered_or_updated(self):
        editing.save_beetle(1, {"sex": ("", "f")}, self.editor)
        editing.save_vial(Vial.objects.get(number=2).pk, {"preparations": ("", "pin")}, self.editor)
        editing.save_beetle(3, {"sex": ("", "f")}, self.other)
        self.assertEqual(self.found(self.editor, mine="1"), [2, 1])
        self.assertContains(self.get(self.editor, mine="1"), "Only what I entered or updated")
        for user in (self.browser, self.insider):
            self.assertEqual(self.found(user, mine="1"), [3, 2, 1])
            self.assertNotContains(self.get(user), "Only what I entered")

    def test_the_vial_of_an_update_is_not_a_record_with_that_number(self):
        Vial.objects.create(pk=7000, number=50, event=Vial.objects.get(number=1).event)
        make_sample(id=8000, vial=50)
        make_sample(id=7000, vial=60)
        editing.save_vial(7000, {"preparations": ("", "pin")}, self.editor)
        self.assertEqual(self.found(self.editor, mine="1"), [8000])

    def test_updated_last(self):
        editing.save_beetle(1, {"sex": ("", "f")}, self.editor)
        editing.save_vial(Vial.objects.get(number=2).pk, {"preparations": ("", "pin")}, self.editor)
        self.assertEqual(self.found(self.insider, sort="updated"), [2, 1, 3])
        self.assertEqual(self.found(self.browser, sort="updated"), [3, 2, 1])
        self.assertContains(self.get(self.insider), "Updated last")
        self.assertNotContains(self.get(self.browser), "Updated last")
        with unlocked():
            Update.objects.filter(table=Update.BEETLE).update(made_at=timezone.now() + timedelta(days=1))
        self.assertEqual(self.found(self.insider, sort="updated"), [1, 2, 3])
        # The later one of the beetle and its vial counts
        with unlocked():
            Update.objects.filter(table=Update.VIAL).update(made_at=timezone.now() + timedelta(hours=1))
        editing.save_vial(Vial.objects.get(number=1).pk, {"preparations": ("", "pin")}, self.editor)
        self.assertEqual(self.found(self.insider, sort="updated"), [1, 2, 3])
        editing.save_beetle(3, {"sex": ("", "f")}, self.editor)
        editing.save_vial(Vial.objects.get(number=3).pk, {"preparations": ("", "pin")}, self.editor)
        with unlocked():
            Update.objects.filter(table=Update.VIAL, number=Vial.objects.get(number=3).pk).update(made_at=timezone.now() + timedelta(days=2))
        self.assertEqual(self.found(self.insider, sort="updated"), [3, 1, 2])
        self.assertIn("updated", browse.SORTS)


class DownloadHintTests(BrowseCase):
    def test_who_may_not_download_is_told_whom_to_ask(self):
        make_sample(id=1, vial=10)
        hint = f"To download the list as a table, ask an administrator for “{LABELS[SAMPLES_DOWNLOAD]}”."
        self.assertIn(hint, said(self.get(self.insider)))
        self.assertNotIn(hint, said(self.get(self.browser)))
        self.assertNotIn(hint, said(self.get(person("taker", SAMPLES_DOWNLOAD))))


class SubspeciesTests(BrowseCase):
    def test_a_species_that_is_only_there_as_subspecies(self):
        make_sample(id=1, vial=1, species="Fictus confusus confusus")
        make_sample(id=2, vial=2, species="Altofictus confusus")
        self.assertEqual(self.found(species="Fictus confusus"), [1])
        self.assertEqual(self.found(species="fictus"), [2, 1])   # one word can be a part of many names
