"""What somebody does not see coming while a page to add a sample is open: what others do in the meantime, and numbers that are given up."""
from datetime import timedelta
from unittest import mock

from django.utils import timezone

from . import editing, shown
from .editing import NEXT
from .locking import BUSY, Busy
from .models import LONG_AGO, Event, Identification, Load, Project, Sample, Update, Vial
from .test_add_pages import ADD, ALL_OF_IT, AddPageCase
from .test_adding import AddingCase
from .testing import Form, make_sample

NUMBER, BEETLE_TOO = "samples_edit_vial", "samples_add_beetle"
WRITE_IT = "Write this number on it."


class WhatThePageShowsTests(AddPageCase):
    """What is new gets all that its page shows, whatever the other sample says by now."""
    def setUp(self):
        super().setUp()
        self.there = make_sample(vial=5, project="Old survey", preparations="pinned", associatedTaxa="Pinus", public=False, species="Alius unus",
                                 identifiedBy="Roe, Rick", dateIdentified="2020", country="Norway")

    def somebody_changes_all_of_it(self, public_from=LONG_AGO):
        editing.save_vial(self.there.vial_id, {
            "preparations": ("pinned", "dry"), "associatedTaxa": ("Pinus", ""), "project": (Project.objects.get(), None), "number": (5, None),
            "public_from": (self.there.vial.public_from, public_from)}, self.superuser)
        editing.save_beetle(self.there.pk, {"identifiedBy": ("Roe, Rick", "Ames, Bo"), "dateIdentified": ("2020", "")}, self.superuser)

    def new(self):
        sample = Sample.objects.select_related("vial__project").latest("pk")
        self.assertNotEqual(sample, self.there)
        return sample

    def test_a_vial_like_another_one(self):
        self.add_page(self.there)
        self.somebody_changes_all_of_it()
        self.send(scientificName="Fictus minor")
        self.assertSaved(f"Saved as vial 6. {WRITE_IT}")
        new = self.new()
        self.assertEqual((new.vial.preparations, new.vial.associatedTaxa, new.vial.project.name, new.vial.public_from, new.vial.number),
                         ("pinned", "Pinus", "Old survey", None, 6))
        self.assertEqual((new.current.identifiedBy, new.current.dateIdentified), ("Roe, Rick", "2020"))
        self.assertEqual(new.vial.event, self.there.vial.event)

    def test_a_pin_like_another_one(self):
        """Which got a number in the meantime."""
        pin = make_sample(vial=None)
        self.add_page(pin)
        editing.save_vial(pin.vial_id, {"number": (None, NEXT)}, self.superuser)
        self.send(scientificName="Fictus minor", country="Norway")
        self.assertIsNone(self.new().vial.number)

    def test_public_like_another_one(self):
        """That one is not public any more, but this page still says "Yes", and somebody saved that."""
        Vial.objects.update(public_from=LONG_AGO)
        self.there.vial.refresh_from_db()
        self.add_page(self.there)
        self.somebody_changes_all_of_it(public_from=None)
        self.send(scientificName="Fictus minor")
        self.assertTrue(self.new().vial.is_public)

    def test_another_beetle(self):
        self.open("samples_add_beetle", self.there)
        self.somebody_changes_all_of_it()
        self.send(scientificName="Fictus minor")
        self.send()   # that vial is public by now, and they know
        self.assertEqual((self.new().vial, self.new().current.identifiedBy, self.new().current.dateIdentified), (self.there.vial, "Roe, Rick", "2020"))

    def test_nothing_is_asked_about_what_is_not_shared(self):
        """Somebody else changed the same field of the other vial. That says nothing about this one."""
        self.add_page(self.there)
        self.somebody_changes_all_of_it()
        self.send(scientificName="Fictus minor", preparations="on a slide", identifiedBy="Doe, Jane")
        self.assertSaved(f"Saved as vial 6. {WRITE_IT}")
        self.assertEqual((self.new().vial.preparations, self.new().current.identifiedBy), ("on a slide", "Doe, Jane"))

    def test_what_nobody_could_type_comes_along(self):
        """The lab's own oddities are not in the way, and no error."""
        Identification.objects.update(dateIdentified="0020")
        self.add_page(self.there)
        self.send(scientificName="Fictus minor")
        self.assertSaved(f"Saved as vial 6. {WRITE_IT}")
        self.assertEqual(self.new().current.dateIdentified, "0020")


class SameEventTests(AddPageCase):
    def test_it_says_that_others_are_from_the_same_event(self):
        """Nobody has to choose that, but after a typing mistake it is good to know."""
        there = make_sample(vial=5, country="Norway", locality="Old Mill", recordedBy="Doe, Jane", eventDate="2017-06-14")
        self.add_page()
        self.send(**ALL_OF_IT, locality="Old Mill")
        self.assertSaved(f"Saved as vial 6. {WRITE_IT} 1 other vial has the same collecting event.")
        self.add_page()
        self.send(**ALL_OF_IT, locality="Old Mill")
        self.assertSaved(f"Saved as vial 7. {WRITE_IT} 2 other vials have the same collecting event.")
        self.assertEqual(there.vial.event.vials.count(), 3)
        self.add_page(there)   # here somebody chose it
        self.send(scientificName="Fictus minor")
        self.assertSaved(f"Saved as vial 8. {WRITE_IT}")
        self.add_page(there)
        self.send(scientificName="Fictus minor", eventDate="15 Jun 2017", numbered="none")
        self.assertSaved(f"Saved as record {Sample.objects.latest('pk').pk}.")
        self.assertEqual(Event.objects.count(), 2)


class NumbersTests(AddingCase):
    """A number that is on a label somewhere is not given to another vial. Images can have it too."""
    def give(self, sample, was, wanted):
        editing.save_vial(sample.vial_id, {"number": (was, wanted)}, self.ann)

    def test_the_highest_vial_became_a_pin(self):
        make_sample(vial=30)
        self.give(self.add(editing.new_vial()), 31, None)
        self.assertEqual(self.add(editing.new_vial()).vial.number, 32)

    def test_a_typing_mistake_does_not_use_up_numbers(self):
        """Nobody has a label with the wrong one."""
        self.give(make_sample(vial=3000), 3000, 30)
        self.assertEqual(self.add(editing.new_vial()).vial.number, 31)

    def test_nor_for_the_vial_itself(self):
        make_sample(vial=30)
        wrong = make_sample(vial=3000)
        self.give(wrong, 3000, NEXT)
        self.assertEqual(Vial.objects.get(pk=wrong.vial_id).number, 31)

    def test_a_number_that_was_too_long_for_the_lab(self):
        """Its database made the largest one of it that there is."""
        make_sample(vial=30)
        odd = make_sample(vial=2 ** 31 - 1)
        self.assertEqual(self.add(editing.new_vial()).vial.number, 31)
        self.give(odd, 2 ** 31 - 1, None)
        self.assertEqual(self.add(editing.new_vial()).vial.number, 32)

    def test_what_the_lab_says_about_its_rows_is_something_else(self):
        make_sample(vial=30)
        load = Load.objects.create(file_name="copy.sqlite", state="loaded")
        Update.objects.create(table="resources", number=1, kind="updated", values={"number": [70, None]}, load=load)
        self.assertEqual(self.add(editing.new_vial()).vial.number, 31)


class TypedNumbersTests(AddPageCase):
    def test_the_page_says_when_it_is_asked_for(self):
        self.add_page()
        self.assertContains(self.page, 'data-field="number" data-when="numbered" data-is="this"')

    def test_what_is_typed_there_is_in_nobodys_way(self):
        """With another choice nobody sees the box, or what is wrong with it."""
        for page in (lambda: self.add_page(), lambda: self.open(NUMBER, make_sample(vial=30))):
            page()
            self.send(**ALL_OF_IT, numbered="this", number="twelve")
            self.assertEqual(self.problems(), {"number": "Enter a whole number."})
            self.send(numbered="none")
            self.assertEqual(self.page.status_code, 302)
        self.assertEqual({vial.number for vial in Vial.objects.all()}, {None})

    def test_somebody_else_gave_it_another_one(self):
        """The choice and the number are one thing: with another choice that number would be gone without a word."""
        for choice, becomes in (("none", None), (NEXT, 31)):
            make_sample(vial=30)
            sample = make_sample(vial=5)
            self.open(NUMBER, sample)
            editing.save_vial(sample.vial_id, {"number": (5, 12)}, self.superuser)
            self.send(numbered=choice)
            self.assertEqual(self.problems(), {"numbered": "Somebody else changed this to \u201c12\u201d in the meantime."})
            self.assertEqual(Form(self.page, "sample-form").values["number"], "12")
            self.send()
            self.assertSaved()
            self.assertEqual(Vial.objects.get(pk=sample.vial_id).number, becomes)
            for table in (Update, Identification, Sample, Vial):
                table.objects.all().delete()

    def test_the_wrong_one_is_not_the_highest(self):
        """What a vial with a typing mistake gets is compared with the numbers of the others."""
        make_sample(vial=30)
        sample = make_sample(vial=3000)
        self.open(NUMBER, sample)
        self.send(number="300")
        self.assertEqual(self.problems(), {"number": "The highest number so far is 30."})
        self.send(numbered=NEXT)
        self.assertSaved()
        self.assertEqual(Vial.objects.get(pk=sample.vial_id).number, 31)

    def test_one_that_another_vial_had(self):
        sample = make_sample(vial=30)
        editing.save_vial(sample.vial_id, {"number": (30, None)}, self.superuser)
        self.add_page()
        self.send(**ALL_OF_IT, numbered="this", number="30")
        self.assertEqual(self.problems(), {"number": "Another vial had this number before."})
        self.assertFalse(Vial.objects.exclude(number=None).exists())
        self.open(NUMBER, sample)   # that one gets it back without a question
        self.send(numbered="this", number="30")
        self.assertSaved()

    def test_or_does_have(self):
        make_sample(vial=30)
        self.add_page()
        self.send(**ALL_OF_IT, numbered="this", number="30")
        self.send()
        self.assertEqual(self.problems(), {"number": "Another vial has this number."})

    def test_one_that_cannot_be_right(self):
        """After the highest number that there is, nobody could get the next one."""
        for number in ("10000000", "2147483647"):
            self.add_page()
            for _ in range(2):
                self.send(**ALL_OF_IT, numbered="this", number=number)
                self.assertEqual(self.problems(), {"number": "Ensure this value is less than or equal to 9999999."})
        self.send(number="9999999")
        self.send()
        self.assertSaved("Saved as vial 9999999.")
        for number in (10_000_000, 10_000_001):
            self.add_page()
            self.send(**ALL_OF_IT)
            self.assertSaved(f"Saved as vial {number}. {WRITE_IT}")


    def test_one_that_does_not_fit_on_the_page_can_go(self):
        """The lab has a vial with a number that is too long to type."""
        for wanted, number in (("none", None), (NEXT, 31)):
            make_sample(vial=30)
            sample = make_sample(vial=2 ** 31 - 1)
            self.open(NUMBER, sample)
            self.send(numbered=wanted)
            self.assertSaved()
            self.assertEqual(Vial.objects.get(pk=sample.vial_id).number, number)
            Update.objects.all().delete()


class HandMadeTests(AddPageCase):
    def test_without_the_fields(self):
        """No page of ours sends this. It is no error."""
        sample = make_sample(vial=5)
        for page, data in ((ADD, {}), (ADD, {"country": "Norway"}), (f"{ADD}?like={sample.pk}", {"numbered": "this"}), (ADD, {"numbered": "this", "number": "x"})):
            for _ in range(2):
                self.assertIn(self.client.post(page, data).status_code, (200, 302), (page, data))
        for left_out in ("numbered", "public", "number", "public_day", "seen"):
            self.add_page()
            values = {name: value for name, value in Form(self.page, "sample-form").values.items() if left_out not in name}
            answer = self.client.post(ADD, values | ALL_OF_IT | {"country": ""})
            self.assertContains(answer, "Not saved yet.")   # the country is empty
            self.assertNotContains(answer, "in the meantime")
            self.assertEqual(self.client.post(ADD, values | ALL_OF_IT | {"number": "12", "public_day": "2099-01-01"}).status_code, 302, left_out)
        new = Vial.objects.exclude(pk=sample.vial_id).order_by("number").values_list("number", "public_from")
        self.assertEqual(list(new), [(number, None) for number in range(6, 11)])   # a box does not count without the choice that needs it


class OneStepTests(AddPageCase):
    """To look at what somebody typed and to save it is one step."""
    def test_nobody_saves_in_between(self):
        sample = make_sample(vial=5, country="Norway")
        for page, typed in ((lambda: self.add_page(), ALL_OF_IT), (lambda: self.add_page(sample), {"scientificName": "Fictus minor"}),
                            (lambda: self.open(BEETLE_TOO, sample), {"scientificName": "Fictus minor"})):
            page()
            self.assertSavedInOneStep(**typed)

    def test_while_a_copy_is_loaded(self):
        self.add_page()
        with mock.patch.object(editing.locking, "_lock", side_effect=Busy):
            self.send(**ALL_OF_IT)
        self.assertEqual(self.problems(), {"": BUSY})
        self.assertFalse(Sample.objects.exists())
        self.send()
        self.assertSaved(f"Saved as vial 1. {WRITE_IT}")


class PressedTwiceTests(AddPageCase):
    """That it is saved already comes first. What else there is to say is about the next one."""
    def test_with_the_number_that_is_on_the_vial(self):
        self.add_page()
        opened = self.page
        self.send(**ALL_OF_IT, numbered="this", number="30")
        self.assertSaved("Saved as vial 30.")
        self.page = opened
        self.send(**ALL_OF_IT | {"eventDate": "last week"}, numbered="this", number="30")   # they typed something else after they went back
        self.assertEqual(self.problems(), {"": "You have saved this already, as vial 30. Save again to add one more."})
        self.send(eventDate="2017")
        self.assertEqual(self.problems(), {"number": "Another vial has this number."})
        self.send(numbered="next")
        self.assertSaved(f"Saved as vial 31. {WRITE_IT}")

    def test_what_they_answered_is_not_asked_again(self):
        self.add_page()
        self.send(**ALL_OF_IT | {"country": ""})
        asked = self.page
        self.send()
        self.assertSaved(f"Saved as vial 1. {WRITE_IT}")
        self.page = asked
        self.send(recordedBy="")
        self.assertEqual(self.problems(), {"": "You have saved this already, as vial 1. Save again to add one more."})
        self.send()
        self.assertEqual(self.problems(), {"recordedBy": "This is still empty."})   # but this is new

    def test_with_an_oddity_that_came_along(self):
        there = make_sample(vial=5, scientificName="Fictus minor", dateIdentified="0020")
        self.add_page(there)
        opened = self.page
        for _ in range(2):
            self.page = opened
            self.send(scientificName="Fictus minor")
        self.assertEqual(self.problems(), {"": "You have saved this already, as vial 6. Save again to add one more."})


class HowPublicTests(AddPageCase):
    """A beetle that is added to a vial is as public as the vial. Nobody has to find out afterwards."""
    def test_the_page_says_so(self):
        later = timezone.now().date() + timedelta(days=9)
        for public_from, said in ((None, ""), (LONG_AGO, " It will be public, like all of vial 5."),
                                  (later, f" It will be public from {shown.day(later.isoformat())}, like all of vial 5.")):
            sample = make_sample(vial=5)
            Vial.objects.update(public_from=public_from)
            self.open(BEETLE_TOO, sample)
            self.assertContains(self.page, f"Another kind of beetle in the same vial.{said}</p>")

    def test_and_so_it_does_when_that_changed_in_the_meantime(self):
        later = timezone.now().date() + timedelta(days=9)
        sample = make_sample(vial=5, public=False)
        for was, now, how in ((None, later, f"public from {shown.day(later.isoformat())}"), (None, LONG_AGO, "public"), (LONG_AGO, None, "not public")):
            Vial.objects.update(public_from=was)
            self.open(BEETLE_TOO, sample)
            editing.save_vial(sample.vial_id, {"public_from": (was, now)}, self.superuser)
            self.send(scientificName="Fictus minor")
            self.assertEqual(self.problems(), {"": f"By now vial 5 is {how}, and that goes for this beetle too. Save again if that is right."})
            self.send()
            self.assertSaved(f"Saved as record {Sample.objects.latest('pk').pk}.")

    def test_which_is_nothing_new_when_the_page_said_so(self):
        self.open(BEETLE_TOO, make_sample(vial=5))
        self.send(scientificName="Fictus minor")
        self.assertSaved(f"Saved as record {Sample.objects.latest('pk').pk}.")
