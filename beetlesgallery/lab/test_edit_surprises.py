"""
What somebody does not see coming while a page to edit a sample is open: what others do in the meantime, what the browser makes of
the page, and that two collecting events become one.
"""
from datetime import timedelta
from unittest import mock

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from . import editing, names, shown
from .locking import BUSY, Busy
from .models import LONG_AGO, Event, Identification, Name, Project, Sample, Update, Vial
from .test_edit_pages import BEETLE, IDENTIFY, VIAL, EditPageCase
from .testing import Form, make_sample, make_species, person

SAME = {"locality": "Old Mill", "recordedBy": "Doe, Jane"}   # with the day this is enough to tell one event from another


class WhatTheBrowserDoesTests(EditPageCase):
    def test_it_does_not_put_old_choices_back(self):
        """After Back the page comes again, with what it says now. A browser that fills in what was chosen before would undo that."""
        for page in (VIAL, BEETLE, IDENTIFY):
            self.open(page, make_sample(vial=1))
            self.assertRegex(self.page.content.decode(), r'<form [^>]*id="sample-form"[^>]* autocomplete="off"')

    def test_line_breaks_stay_where_nobody_touched_them(self):
        """A box for one line has no room for them. For the browser "one\\ntwo" would be another text then."""
        odd = {"geodeticDatum": "one\ntwo", "verbatimCoordinates": "N 1\nE 2", "fieldNumber": "A\n1"}
        sample = make_sample(vial=1, associatedOccurrences="1\n2", verbatimIdentification="Fictus\nminor", species="Fictus minor", **odd)
        for page, typed in ((VIAL, {"county": "Clay"}), (BEETLE, {"sex": "1 f"})):
            form = self.open(page, sample)
            with_breaks = [name for name, value in form.initial.items() if "\n" in str(value)]
            self.assertEqual(len(with_breaks), 3 if page == VIAL else 2)
            for name in with_breaks:
                self.assertContains(self.page, f'<textarea name="{name}"')
            for name in typed:
                self.assertContains(self.page, f'<input type="text" name="{name}"')
            self.send(**typed)
            self.assertSaved()
        self.assertEqual([update.values for update in Update.objects.order_by("id")], [{"county": ["", "Clay"]}, {"sex": ["", "1 f"]}])

    def test_nor_while_there_is_still_a_question(self):
        """What somebody else made one line in the meantime still has the line breaks of the one who has to decide."""
        sample = make_sample(vial=1, geodeticDatum="one\ntwo")
        self.open(VIAL, sample)
        editing.save_vial(sample.vial_id, {"geodeticDatum": ("one\ntwo", "three")}, self.superuser)
        self.send(geodeticDatum="one\r\nfour")
        self.assertEqual(self.problems(), {"geodeticDatum": "This was changed to \u201cthree\u201d in the meantime."})
        self.assertContains(self.page, '<textarea name="geodeticDatum"')
        self.send()
        self.assertSaved()
        self.assertEqual(Event.objects.get().geodeticDatum, "one\nfour")

    def test_an_old_way_to_break_a_line(self):
        """An old Mac wrote "\\r". A browser sends back the usual one, and that is no change that somebody made."""
        sample = make_sample(vial=1, labNotes="one\rtwo")
        self.open(VIAL, sample)
        self.send(county="Clay")
        self.assertSaved()
        self.open(VIAL, sample)
        self.send(labNotes="one\r\ntwo\r\nthree")
        self.assertSaved()
        self.assertEqual(Vial.objects.get().labNotes, "one\ntwo\nthree")

    def test_a_page_that_somebody_made_by_hand(self):
        sample = make_sample(vial=1, species="Fictus minor")
        for page, typed in ((VIAL, {"county": "Clay"}), (BEETLE, {"sex": "1 f"})):
            self.open(page, sample)
            self.send(**typed, touched="county sex nothing __class__", sure="nothing", only="nothing", then="nothing")
            self.assertSaved()
        self.assertEqual((Event.objects.get().county, Sample.objects.get().sex), ("Clay", "1 f"))

    def test_a_date_that_nobody_can_mean(self):
        """The lab can have the year 17 for 2017. It says so, and it is not in the way of anything else."""
        sample = make_sample(vial=1, eventDate="0017-06-14", dateIdentified="0018", species="Fictus minor")
        self.assertEqual(self.open(VIAL, sample)["eventDate"].value(), "14 Jun 0017")
        self.send(county="Clay")
        self.assertSaved()
        self.open(VIAL, sample)
        self.send(eventDate="14 Jun 2017")
        self.assertSaved()
        self.open(BEETLE, sample)
        self.send(sex="1 f")
        self.assertSaved()

    def test_what_comes_back_the_same_is_not_changed(self):
        """Whatever it is, and whether or not it can be read."""
        sample = make_sample(vial=1)
        self.open(VIAL, sample)
        self.send(**{"eventDate": "some day", "initial-eventDate": "some day", "public": "", "initial-public": "", "county": "Clay"})
        self.assertSaved()
        self.assertEqual(Update.objects.get().values, {"county": ["", "Clay"]})


class HandMadeTests(EditPageCase):
    """What no page of ours sends gets an answer too."""
    def post(self, page, **data):
        self.open(page, make_sample(vial=1))
        self.page = self.client.post(self.page.request["PATH_INFO"], data)

    def test_without_the_fields(self):
        for data in ({"county": "Clay"}, {"county": "Clay", "public_day": "soon"}, {"county": "Clay", "public_day": "soon", "initial-public_day": "soon"},
                     {"public": "yes", "initial-public": "no", "public_day": "soon", "initial-public_day": "soon"}):
            with self.subTest(data=data):
                self.post(VIAL, **data)
                self.assertIn(self.page.status_code, (200, 302))

    def test_something_new_that_was_there_before(self):
        """There is nothing that it was when they opened the page."""
        same = {"scientificName": "Fictus novus", "identifiedBy": "Roe, Rick"}
        self.post(IDENTIFY, **same, **{f"initial-{name}": text for name, text in same.items()}, **{"seen-public": LONG_AGO.isoformat()})
        self.assertEqual(self.problems(), {"scientificName": "This name is not in our species list."})

    def test_letters_that_no_database_takes(self):
        for name in ("project", "county", "eventDate", "coordinates", "labNotes"):
            self.open(VIAL, make_sample(vial=1))
            self.send(**{name: "a\0b"})
            self.assertEqual(list(self.problems()), [name])
        for page in (BEETLE, IDENTIFY, "samples_add_beetle"):   # these look up the species for the links below the box
            self.open(page, make_sample(vial=1))
            self.send(scientificName="Fictus\0minor", identifiedBy="Doe, Jane", individualCount="1")
            self.assertEqual(self.problems(), {"scientificName": "Null characters are not allowed."})

    def test_a_beetle_that_nobody_identified(self):
        self.open(IDENTIFY, make_sample(vial=1))
        self.send(**{"seen-said": "5"}, scientificName="Fictus novus", identifiedBy="Doe, Jane")
        self.assertEqual(list(self.problems()), ["scientificName"])


class LaterDayTests(EditPageCase):
    def test_it_is_later(self):
        """Or the vial would be public at once: "2026" for 2027, or "27" for 2027."""
        today = timezone.now().date()
        for sample in (make_sample(vial=1, public=False), make_sample(vial=2, public_from=today + timedelta(days=9))):
            for day in ("0027-01-15", "2020-05-06", today.isoformat()):
                self.open(VIAL, sample)
                for _ in range(2):   # to save again is no answer to this
                    self.send(public="later", public_day=day)
                    self.assertEqual(self.problems(), {"public_day": "Choose a day after today, or “Yes” to make it public now."})
            self.send(public_day=(today + timedelta(days=1)).isoformat())
            self.assertSaved()
        self.assertEqual({vial.public_from for vial in Vial.objects.all()}, {today + timedelta(days=1)})

    def test_the_day_came_while_the_page_was_open(self):
        sample = make_sample(vial=1, public_from=timezone.now().date() + timedelta(days=9))
        self.open(VIAL, sample)
        Vial.objects.update(public_from=timezone.now().date())   # and not by itself: somebody made that day an earlier one
        self.send(county="Clay")
        self.assertEqual(self.problems(), {"": "By now vial 1 is public, and so is what you write here. Save again if that is right."})
        self.send()
        self.assertSaved()
        self.assertEqual(Vial.objects.get().public_from, timezone.now().date())

    def test_or_went_by(self):
        """Nobody changed it, so it is no typing mistake."""
        day = timezone.now().date() + timedelta(days=1)
        self.open(VIAL, make_sample(vial=1, public_from=day))
        with mock.patch.object(timezone, "now", return_value=timezone.now() + timedelta(days=2)):
            self.send(county="Clay")
            self.assertSaved()
        self.assertEqual((Vial.objects.get().public_from, Event.objects.get().county), (day, "Clay"))

    def test_a_day_that_nobody_can_read(self):
        for day, said in (("soon", "Write it like 14 Jun 2030."), ("Jun 2050", "Write it like 14 Jun 2030."), ("6/7/2050", "This can be more than one day.")):
            self.open(VIAL, make_sample(vial=1, public=False))
            self.send(public="later", public_day=day)
            self.assertEqual(self.problems(), {"public_day": said})
        self.assertEqual(self.offers("public_day"), ["7 Jun 2050", "6 Jul 2050"])


class NotAskedForTests(EditPageCase):
    """The day from which a vial is public is only asked for when that is later. Else nobody sees the box, or what is wrong with it."""
    def test_what_is_wrong_with_it_is_in_nobodys_way(self):
        for choice in ("no", "yes"):
            self.open(VIAL, make_sample(vial=1, public=False))
            self.send(public="later", public_day="soon", county="Clay")
            self.assertEqual(list(self.problems()), ["public_day"])
            self.send(public=choice)   # and "soon" is still in the box
            self.assertSaved()
            self.assertEqual(Vial.objects.get().is_public, choice == "yes")
            Sample.objects.all().delete()
            Vial.objects.all().delete()

    def test_somebody_else_chose_another_day(self):
        """The choice and the day are one thing: with "Yes" that other day would be gone without a word."""
        first, other = (timezone.now().date() + timedelta(days=days) for days in (5, 900))
        sample = make_sample(vial=1, public_from=first)
        for choice, public_from in (("yes", timezone.now().date()), ("no", None)):
            with self.subTest(choice=choice):
                Vial.objects.update(public_from=first)
                self.open(VIAL, sample)
                editing.save_vial(sample.vial_id, {"public_from": (first, other)}, self.superuser)
                self.send(public=choice)
                self.assertEqual(self.problems(), {"public": f"This was changed to \u201c{shown.day(other.isoformat())}\u201d in the meantime."})
                self.assertEqual(Vial.objects.get().public_from, other)
                self.assertEqual(Form(self.page, "sample-form").values["public_day"], shown.day(other.isoformat()))   # nobody typed the first one again
                self.send()
                self.assertSaved()
                self.assertEqual(Vial.objects.get().public_from, public_from)

    def test_or_was_first_to_choose_one(self):
        """Who chooses "From a later day" without a day does not get that of somebody else."""
        other, mine = (timezone.now().date() + timedelta(days=days) for days in (6, 7))
        sample = make_sample(vial=1, public=False)
        self.open(VIAL, sample)
        editing.save_vial(sample.vial_id, {"public_from": (None, other)}, self.superuser)
        self.send(public="later")
        self.assertEqual(self.problems(), {
            "public_day": f"Choose the day. This was changed to \u201c{shown.day(other.isoformat())}\u201d in the meantime."})
        self.send(public_day=mine.isoformat())
        self.assertSaved()
        self.assertEqual(Vial.objects.get().public_from, mine)

    def test_the_page_says_when_it_is_asked_for(self):
        self.open(VIAL, make_sample(vial=1))
        self.assertContains(self.page, 'data-field="public_day" data-when="public" data-is="later"')
        self.assertContains(self.page, 'data-field="country">')

    def test_or_made_it_public(self):
        first, mine = (timezone.now().date() + timedelta(days=days) for days in (5, 7))
        sample = make_sample(vial=1, public_from=first)
        self.open(VIAL, sample)
        editing.save_vial(sample.vial_id, {"public_from": (first, timezone.now().date())}, self.superuser)
        self.send(public_day=mine.isoformat())
        self.assertEqual(self.problems(), {"public": "This was changed to \u201cYes\u201d in the meantime."})
        self.send()
        self.assertSaved()
        self.assertEqual(Vial.objects.get().public_from, mine)

    def test_both_chose_another_day(self):
        first, other, mine = (timezone.now().date() + timedelta(days=days) for days in (5, 6, 7))
        sample = make_sample(vial=1, public_from=first)
        self.open(VIAL, sample)
        editing.save_vial(sample.vial_id, {"public_from": (first, other)}, self.superuser)
        self.send(public_day=mine.isoformat())
        self.assertEqual(self.problems(), {"public_day": f"This was changed to \u201c{shown.day(other.isoformat())}\u201d in the meantime."})
        self.send()
        self.assertSaved()
        self.assertEqual(Vial.objects.get().public_from, mine)


class WhatIsThereNowTests(EditPageCase):
    """What somebody did not touch says what is there now, when their page comes back."""
    def test_what_nobody_can_read_can_be_corrected(self):
        """And somebody else can be first at that too."""
        sample = make_sample(vial=1, eventDate="2017-06-31", minimumElevationInMeters=99999)
        self.open(VIAL, sample)
        self.send(eventDate="30 Jun 2017")
        self.assertSaved()
        self.open(VIAL, sample)
        editing.save_vial(sample.vial_id, {"minimumElevationInMeters": (99999, 30)}, self.superuser)
        self.send(minimumElevationInMeters="33")
        self.assertEqual(self.problems(), {"minimumElevationInMeters": "This was changed to \u201c30\u201d in the meantime."})
        self.send()
        self.assertSaved()
        self.assertEqual((Event.objects.get().eventDate, Event.objects.get().minimumElevationInMeters), ("2017-06-30", 33))

    def test_what_somebody_else_changed(self):
        sample = make_sample(vial=1, country="Norway", eventDate="2017", project="Old survey", public=False, labNotes="one\ntwo")
        self.open(VIAL, sample)
        editing.save_vial(sample.vial_id, {"country": ("Norway", "Sweden"), "eventDate": ("2017", "2017-06-14"), "coordinates": (None, (59.5, 18.25)),
                                           "project": (sample.vial.project, None), "public_from": (None, LONG_AGO), "labNotes": ("one\ntwo", "")},
                          self.superuser)
        self.send(county="Clay", minimumElevationInMeters="high")
        self.assertEqual({*self.problems()}, {"", "minimumElevationInMeters"})   # it is public by now
        values = Form(self.page, "sample-form").values
        now = {"country": "Sweden", "eventDate": "14 Jun 2017", "coordinates": "59.5, 18.25", "project": "", "public": "yes", "labNotes": "", "county": "Clay"}
        self.assertEqual({name: values[name] for name in now}, now)
        self.send(minimumElevationInMeters="30")
        self.assertSaved()
        self.assertEqual(Update.objects.latest("id").values, {"county": ["", "Clay"], "minimumElevationInMeters": [None, 30]})

    def test_none_at_all_is_not_empty(self):
        """The lab has many samples with 0 beetles."""
        sample = make_sample(vial=1, individualCount=2)
        for now, said in ((0, "changed to \u201c0\u201d"), (None, "made empty")):
            self.open(BEETLE, sample)
            editing.save_beetle(sample.pk, {"individualCount": (Sample.objects.get().individualCount, now)}, self.superuser)
            self.send(individualCount="3")
            self.assertEqual(self.problems(), {"individualCount": f"This was {said} in the meantime."})

    def test_what_is_typed_goes_with_it(self):
        """120 is higher than what the page said when they opened it, but not than what somebody else wrote since."""
        sample = make_sample(vial=1, minimumElevationInMeters=100, maximumElevationInMeters=200)
        self.open(VIAL, sample)
        editing.save_vial(sample.vial_id, {"minimumElevationInMeters": (100, 150)}, self.superuser)
        self.send(maximumElevationInMeters="120")
        self.assertEqual(self.problems(), {"maximumElevationInMeters": "This is lower than the elevation."})
        self.assertEqual(Form(self.page, "sample-form").values["minimumElevationInMeters"], "150")

    def test_after_somebody_identified_it_again(self):
        sample = make_sample(vial=1, species="Alius unus", identifiedBy="Doe, Jane")
        self.open(BEETLE, sample)
        editing.identify_again(sample.pk, {"scientificName": "Fictus minor", "identifiedBy": "Ames, Bo"}, self.superuser, name=Name(name="Fictus minor"))
        self.send(identificationRemarks="wing damaged")
        values = Form(self.page, "sample-form").values
        self.assertEqual([values[name] for name in ("scientificName", "identifiedBy", "identificationRemarks")], ["Fictus minor", "Ames, Bo", "wing damaged"])


class OneStepTests(EditPageCase):
    """To look at what somebody typed and to save it is one step."""
    def test_nobody_saves_in_between(self):
        make_species("Fictus minor")
        sample = make_sample(vial=1, species="Alius unus")
        for page, typed in ((VIAL, {"county": "Clay"}), (BEETLE, {"sex": "1 f"}), (IDENTIFY, {"scientificName": "Fictus minor", "identifiedBy": "Roe, Rick"})):
            with self.subTest(page=page):
                self.open(page, sample)
                self.assertSavedInOneStep(**typed)

    def test_while_a_copy_is_loaded(self):
        """What they typed is still there, and they can save it after that."""
        self.open(VIAL, make_sample(vial=1))
        with mock.patch.object(editing.locking, "_lock", side_effect=Busy):
            self.send(country="Norway")
        self.assertEqual(self.problems(), {"": BUSY})
        self.assertEqual(Form(self.page, "sample-form").values["country"], "Norway")
        self.assertFalse(Update.objects.exists())
        self.send()
        self.assertSaved()

    def test_the_switch_day_was_undone(self):
        """While somebody typed another number. They read that this is not saved, and all else is."""
        for number, typed in enumerate(({"number": "7"}, {"numbered": "none"}, {}), 1):
            editing.start(self.ann)
            sample = make_sample(vial=number)
            self.open(VIAL, sample)
            editing.go_back()
            self.send(country="Norway", **typed)
            if typed:
                self.assertEqual(self.problems(), {"": "The lab's own site gives the vial numbers again, so this one stays as it is. Save again to save the rest."})
                self.assertFalse(Update.objects.filter(number=sample.vial_id).exists())
                self.send()
            self.assertSaved()
            vial = Vial.objects.select_related("event").get(pk=sample.vial_id)
            self.assertEqual((vial.number, vial.event.country), (number, "Norway"))


class QuestionsTests(EditPageCase):
    def test_an_answer_is_to_one_question(self):
        """When it became another question, because of what somebody else did, it is asked."""
        sample = make_sample(vial=1, eventDate="2017-06-14", species="Fictus minor")
        self.open(BEETLE, sample)
        self.send(dateIdentified="1 Jun 2017")
        self.assertEqual(self.problems(), {"dateIdentified": "That is before it was collected: 14 Jun 2017."})
        editing.save_vial(sample.vial_id, {"eventDate": ("2017-06-14", "2019-06-14")}, self.superuser)
        self.send()
        self.assertEqual(self.problems(), {"dateIdentified": "That is before it was collected: 14 Jun 2019."})
        self.send()
        self.assertSaved()

    def test_every_question_keeps_its_answer(self):
        """Also with two of them, and while something else is still wrong."""
        make_sample(vial=1, country="United States", project="Old survey")
        self.open(VIAL, make_sample(vial=2))
        self.send(country="USA", project="New survey", eventDate="last week")
        self.assertEqual(set(self.problems()), {"country", "project", "eventDate"})
        self.send()
        self.assertEqual(set(self.problems()), {"eventDate"})
        self.send(eventDate="2017")
        self.assertSaved()


class OneEventTests(EditPageCase):
    """Two events that say the same become one. From then on a correction is for the vials of both, so somebody has to know."""
    def setUp(self):
        super().setUp()
        self.other = make_sample(vial=9, eventDate="2019-06-14", **SAME)
        self.sample = make_sample(vial=1, eventDate="2019-06-15", **SAME)

    def test_it_is_a_question(self):
        self.open(VIAL, self.sample)
        self.send(eventDate="14 Jun 2019", county="")
        self.assertEqual(self.problems(), {"eventDate": "Vial 9 has exactly the same collecting event. They will share it from now on."})
        self.assertEqual(Event.objects.count(), 2)
        self.send()
        self.assertSaved()
        self.assertEqual(Event.objects.get().vials.count(), 2)

    def test_with_which_vials(self):
        event = self.other.vial.event
        for number in (7, 8, None):
            Vial.objects.create(number=number, event=event)
        self.open(VIAL, self.sample)
        self.send(eventDate="14 Jun 2019")
        self.assertIn("Vial 7 and 3 others have exactly the same", self.problems()["eventDate"])
        Vial.objects.filter(number=7).delete()
        self.send()   # that is another question
        self.assertIn("Vial 8 and 2 others have exactly the same", self.problems()["eventDate"])
        Vial.objects.filter(number=8).delete()
        self.send()
        self.assertIn("Vial 9 and 1 other have exactly the same", self.problems()["eventDate"])

    def test_with_a_pin(self):
        """There can be many pins, and the answer is only about this one."""
        pins = [make_sample(eventDate="2020-06-14", **SAME | {"recordedBy": who}) for who in ("Doe, Jane", "Poe, Pat")]
        self.open(VIAL, self.sample)
        self.send(eventDate="14 Jun 2020")
        self.assertEqual(self.problems(), {"eventDate": f"Record {pins[0].pk} has exactly the same collecting event. They will share it from now on."})
        self.send(recordedBy="Poe, Pat")
        self.assertIn(f"Record {pins[1].pk} has exactly the same", " ".join(self.problems().values()))
        self.assertEqual(Event.objects.count(), 4)
        self.send()
        self.assertSaved()
        self.assertEqual(Vial.objects.get(number=1).event, pins[1].vial.event)

    def test_also_for_only_this_one(self):
        make_sample(vial=Vial.objects.create(number=2, event=self.sample.vial.event).number)
        self.open(VIAL, self.sample)
        self.send(eventDate="14 Jun 2019", only="this")
        self.assertEqual(list(self.problems()), ["eventDate"])
        self.send()
        self.assertSaved()
        self.assertEqual(dict(Vial.objects.values_list("number", "event__eventDate")), {1: "2019-06-14", 2: "2019-06-15", 9: "2019-06-14"})
        self.assertEqual(Event.objects.count(), 2)

    def test_after_the_other_questions(self):
        """And together with one about the same field: each of them is asked once."""
        for sample in (self.other, self.sample):
            Event.objects.filter(pk=sample.vial.event_id).update(eventDate="2019-06-14", first_day="2019-06-14", last_day="2019-06-14")
        Event.objects.filter(pk=self.other.vial.event_id).update(country="USA")
        for number in (3, 4):
            make_sample(vial=number, country="United States")
        self.open(VIAL, self.sample)
        self.send(country="USA")
        self.assertEqual(self.problems(), {"country": "Here it is written another way."})
        self.send()
        self.assertEqual(self.problems(), {"country": "Vial 9 has exactly the same collecting event. They will share it from now on."})
        self.assertEqual(self.offers("country"), [])
        self.send()
        self.assertSaved()

    def test_an_event_is_not_joined_to_itself(self):
        """Two people make the same correction. The second one has nothing left to do, and nothing to answer."""
        self.open(VIAL, self.sample)
        editing.save_vial(self.sample.vial_id, {"county": ("", "Clay")}, self.superuser)
        self.send(county="Clay")
        self.assertSaved("There was nothing to save.")

    def test_not_when_it_is_no_more_than_a_likeness(self):
        for typed in ({"eventDate": "June 2019"}, {"eventDate": "14 Jun 2019", "samplingEffort": "a day"}, {"preparations": "pinned"}):
            self.open(VIAL, self.sample)
            self.send(**typed)
            self.assertSaved()
        self.assertEqual(Event.objects.count(), 2)

    def test_a_vial_joined_the_event_while_the_page_was_open(self):
        """The page had nothing to choose then, and what is typed there would be for both."""
        self.open(VIAL, self.sample)
        self.assertNotContains(self.page, 'name="only"')
        make_sample(vial=Vial.objects.create(number=2, event=self.sample.vial.event).number)
        self.send(county="Clay")
        self.assertEqual(self.problems(), {"": "2 vials are from this event now. Choose for which of them this is, and save again."})
        self.send(only="this")
        self.assertSaved()
        self.assertEqual(dict(Vial.objects.values_list("number", "event__county")), {1: "Clay", 2: "", 9: ""})

    def test_somebody_is_told_so_also_after_another_problem(self):
        """The page comes back for something else first, and does not take the second vial for one that they know of."""
        self.open(VIAL, self.sample)
        make_sample(vial=Vial.objects.create(number=2, event=self.sample.vial.event).number)
        self.send(project="New survey")
        self.assertEqual(list(self.problems()), ["project"])
        self.send(samplingEffort="a day")
        self.assertEqual(list(self.problems()), [""])
        self.send()
        self.assertSaved("Saved for all 2 vials of this event.")

    def test_which_is_no_trouble_for_what_is_about_the_vial_alone(self):
        self.open(VIAL, self.sample)
        make_sample(vial=Vial.objects.create(number=2, event=self.sample.vial.event).number)
        self.send(preparations="pinned")
        self.assertSaved()

    def test_or_left_it(self):
        """Then what is typed there is not for all of them that the page was about."""
        second = make_sample(vial=Vial.objects.create(number=2, event=self.sample.vial.event).number)
        self.open(VIAL, self.sample)
        editing.save_vial(second.vial_id, {"samplingEffort": ("", "a week")}, self.superuser, only_this=True)
        self.send(samplingEffort="a day")
        self.assertEqual(self.problems(), {"": "No other vial is from this event any more. Save again if this is for this one alone."})
        self.send()
        self.assertSaved()

    def test_as_many_as_before_but_others(self):
        """The page was about vials 1 and 2. Vial 1 is from another event by now, together with vial 9."""
        make_sample(vial=Vial.objects.create(number=2, event=self.sample.vial.event).number)
        self.open(VIAL, self.sample)
        self.assertContains(self.page, "2 vials are from this event.")
        editing.save_vial(self.sample.vial_id, {"eventDate": ("2019-06-15", "2019-06-14")}, self.superuser, only_this=True)
        self.send(county="Clay")
        self.assertEqual(self.problems(), {"": "2 vials are from this event now. Choose for which of them this is, and save again."})
        self.assertEqual(set(Event.objects.values_list("county", flat=True)), {""})

    def test_which_is_no_trouble_for_only_this_one(self):
        second = make_sample(vial=Vial.objects.create(number=2, event=self.sample.vial.event).number)
        self.open(VIAL, self.sample)
        make_sample(vial=Vial.objects.create(number=3, event=self.sample.vial.event).number)
        self.send(county="Clay", only="this")
        self.assertSaved()
        self.assertEqual((Vial.objects.get(number=1).event.county, Vial.objects.get(pk=second.vial_id).event.county), ("Clay", ""))


class IdentifiedAgainTests(EditPageCase):
    """What somebody corrects is about the identification that they saw, and not about a new one."""
    def setUp(self):
        super().setUp()
        self.sample = make_sample(vial=1, species="Alius unus", identifiedBy="Doe, Jane")
        self.open(BEETLE, self.sample)
        said = {"scientificName": "Fictus minor", "identifiedBy": "Ames, Bo"}
        editing.identify_again(self.sample.pk, said, self.superuser, name=Name(name="Fictus minor"))

    def remarks(self):
        return dict(Identification.objects.values_list("identifiedBy", "identificationRemarks"))

    def test_somebody_else_did_so_in_the_meantime(self):
        self.send(identificationRemarks="wing damaged", sex="1 f")
        self.assertEqual(self.problems(), {"": "It was identified in the meantime: Fictus minor, Ames, Bo. Save again to change that one."})
        self.assertEqual(self.remarks(), {"Doe, Jane": "", "Ames, Bo": ""})
        self.send()
        self.assertSaved()
        self.assertEqual(self.remarks(), {"Doe, Jane": "", "Ames, Bo": "wing damaged"})

    def test_they_are_told_so_also_after_another_problem(self):
        self.send(individualCount="many")
        self.assertEqual(list(self.problems()), ["individualCount"])
        self.send(individualCount="3", identificationRemarks="wing damaged")
        self.assertEqual(list(self.problems()), [""])
        self.assertEqual(self.remarks(), {"Doe, Jane": "", "Ames, Bo": ""})
        self.send()
        self.assertSaved()

    def test_or_together_with_it(self):
        self.send(dateIdentified="last week")
        self.assertEqual(set(self.problems()), {"", "dateIdentified"})

    def test_which_is_no_trouble_for_what_is_about_the_beetle(self):
        self.send(sex="1 f", individualCount="3")
        self.assertSaved()
        self.assertEqual(Update.objects.latest("id").values, {"sex": ["", "1 f"], "individualCount": [None, 3]})


class ProjectTests(EditPageCase):
    def test_capitals_that_differ_from_one_language_to_another(self):
        """The database keeps a name only once, whatever its capitals are. What it takes for the same is found by the same rule."""
        for there, typed in (("istanbul survey", "\u0130stanbul survey"), ("Stra\u00dfe", "STRASSE"), ("\u039f\u0394\u039f\u03a3", "\u03bf\u03b4\u03bf\u03c2")):
            with self.subTest(there=there):
                Project.objects.create(name=there)
                self.open(VIAL, make_sample(vial=1))
                self.send(project=typed)
                if self.page.status_code == 200:   # for this database it is another one
                    self.assertEqual(self.problems(), {"project": "There is no project with this name yet."})
                    self.send()
                self.assertSaved()
                self.assertIn(Vial.objects.get(number=1).project.name, (there, typed))


class WhoIsFirstTests(TestCase):
    """Two people save at the same moment. Neither waits for the other for ever, and nothing is left half."""
    @classmethod
    def setUpTestData(cls):
        cls.ann = person("ann")
        cls.minor, cls.unus = make_species("Fictus minor"), make_species("Alius unus")

    def setUp(self):
        editing.start(self.ann)

    def order(self, save):
        """The tables of names and identifications, in the order in which they are locked or written to."""
        with CaptureQueriesContext(connection) as queries:
            save()
        return [table for query in queries for table in ("lab_name", "lab_identification")
                if query["sql"].startswith((f'UPDATE "{table}"', f'INSERT INTO "{table}"')) or f'FROM "{table}"' in query["sql"] and "FOR UPDATE" in query["sql"]]

    def test_first_the_name_and_then_what_has_it(self):
        """Who decides about a name does it in this order too, and so does an update of our species list."""
        sample = make_sample(vial=1, species="Alius unus", individualCount=2)
        one, two = (Name.objects.create(name=f"Fictus {name}", taxon=self.minor) for name in ("unus", "duo"))
        for save in (lambda: editing.identify_again(sample.pk, {"scientificName": one.name}, self.ann, name=one),
                     lambda: editing.save_beetle(sample.pk, {"scientificName": (one.name, two.name)}, self.ann, name=two),
                     lambda: editing.move(sample.pk, None, self.ann, some=(1, "")),
                     lambda: names.decide(two.pk, None, self.ann, two.stamp),
                     lambda: names.our_list_updated({self.minor.valid_species_id: self.unus.valid_species_id, "made-up x": "made-up y"})):
            order = self.order(save)
            self.assertEqual(order, sorted(order, reverse=True))
            self.assertEqual(set(order), {"lab_name", "lab_identification"})

    def test_somebody_decides_about_the_name_that_it_had(self):
        """While it gets another name, about which nobody has decided yet. The old answer is not about this beetle any more."""
        old, new = (Name.objects.create(name=f"Fictus {name}") for name in ("vetus", "novus"))
        sample = make_sample(vial=1, scientificName="Fictus vetus", name=old)
        keep = names.keep

        def somebody_decides(name):
            Identification.objects.filter(name=old).update(taxon=self.minor)
            return keep(name)

        with mock.patch.object(names, "keep", somebody_decides):
            editing.save_beetle(sample.pk, {"scientificName": ("Fictus vetus", "Fictus novus")}, self.ann, name=new)
        said = Identification.objects.get()
        self.assertEqual((said.name, said.taxon), (new, None))

    def test_somebody_decides_about_the_name_while_some_of_them_go(self):
        """Then those are of that species too: the page of the names does not know a record that is not there yet."""
        name = Name.objects.create(name="Fictus novus")
        sample = make_sample(vial=1, scientificName="Fictus novus", name=name, individualCount=2)
        hold = names.hold

        def somebody_decides(identifications):
            Identification.objects.filter(name=name).update(taxon=self.minor)
            return hold(identifications)

        with mock.patch.object(names, "hold", somebody_decides):
            editing.move(sample.pk, None, self.ann, some=(1, ""))
        self.assertEqual([said.taxon for said in Identification.objects.all()], [self.minor, self.minor])
