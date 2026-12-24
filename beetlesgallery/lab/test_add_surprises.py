"""What somebody does not see coming while a page to add a sample is open: what others do in the meantime, and numbers that are given up."""
from functools import partial

from . import editing
from .editing import NEXT
from .models import LONG_AGO, Event, Identification, Load, Project, Sample, Update, Vial
from .test_add_pages import ADD, ALL_OF_IT, AddPageCase
from .test_adding import AddingCase
from .testing import Form, make_sample

NUMBER = "samples_edit_vial"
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
        self.give(self.add(editing.new_vial), 31, None)
        self.assertEqual(self.add(editing.new_vial).vial.number, 32)

    def test_a_typing_mistake_does_not_use_up_numbers(self):
        """Nobody has a label with the wrong one."""
        self.give(make_sample(vial=3000), 3000, 30)
        self.assertEqual(self.add(editing.new_vial).vial.number, 31)

    def test_a_number_that_was_too_long_for_the_lab(self):
        """Its database made the largest one of it that there is."""
        make_sample(vial=30)
        odd = make_sample(vial=2 ** 31 - 1)
        self.assertEqual(self.add(editing.new_vial).vial.number, 31)
        self.give(odd, 2 ** 31 - 1, None)
        self.assertEqual(self.add(editing.new_vial).vial.number, 32)

    def test_what_the_lab_says_about_its_rows_is_something_else(self):
        make_sample(vial=30)
        load = Load.objects.create(file_name="copy.sqlite", state="loaded")
        Update.objects.create(table="resources", number=1, kind="updated", values={"number": [70, None]}, load=load)
        self.assertEqual(self.add(editing.new_vial).vial.number, 31)


class TypedNumbersTests(AddPageCase):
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
        self.add_page()
        for left_out in ("numbered", "public", "number", "public_day", "seen"):
            values = {name: value for name, value in Form(self.page, "sample-form").values.items() if left_out not in name}
            answer = self.client.post(ADD, values | ALL_OF_IT | {"country": ""})
            self.assertContains(answer, "Not saved yet.")   # the country is empty
            self.assertNotContains(answer, "in the meantime")
            self.assertIn(self.client.post(ADD, values | ALL_OF_IT).status_code, (200, 302), left_out)


class StartTests(AddingCase):
    def test_the_event_is_the_one_of_that_vial_now(self):
        """What somebody corrects there is right here too: they are from one event."""
        there = make_sample(vial=5, country="Freedonia")
        start = partial(editing.new_vial, there.pk)
        editing.save_vial(there.vial_id, {"country": ("Freedonia", "Sylvania")}, self.ann)
        self.assertEqual(self.add(start).vial.event.country, "Sylvania")
