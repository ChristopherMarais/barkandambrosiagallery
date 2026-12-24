"""Adding a vial or a beetle: what comes along from one that is like it, which number it gets, and that it is added once."""
from datetime import date, timedelta
from functools import partial
from uuid import uuid4

from django.test import TestCase
from django.utils import timezone

from . import editing, names
from .editing import NEXT, Again, Clash, Closed, add, new_beetle, new_vial
from .models import LONG_AGO, Event, Identification, Project, Sample, Update, Vial
from .testing import make_sample, make_species, person

KNOWN = {"locality": "Old Mill", "recordedBy": "Doe, Jane", "eventDate": "2019-06-14"}   # enough to tell one event from another
IN_COMMON = {"associatedTaxa": "Pinus", "preparations": "pinned", "storageLocation": "Freezer 2", "rightsHolder": "A", "ownerInstitutionCode": "B",
             "institutionCode": "C", "collectionCode": "D"}


class AddingCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.ann = person("ann@example.org")

    def setUp(self):
        editing.start(self.ann)

    def add(self, start, name=None, once=None, **filled_in):
        """Add this, with {field: what somebody fills in}. Returns the sample, as it is in the database."""
        new = start()
        things = (new.vial.event, new.vial, new, new.current)
        now = {field: getattr(next(one for one in things if type(one) is editing.TABLE_OF[field]), field) for field in filled_in}
        sample = add(start, {field: (now[field], value) for field, value in filled_in.items()}, self.ann, name=name and names.typed_here(name), once=once)
        return Sample.objects.select_related("vial__event").get(pk=sample.pk)

    def like(self, sample, **filled_in):
        return self.add(partial(new_vial, sample.pk), **filled_in)


class NewVialTests(AddingCase):
    def test_all_that_somebody_fills_in(self):
        minor = make_species("Fictus minor")
        sample = self.add(new_vial, name="Fictus minor", country="Freedonia", eventDate="2019-06", coordinates=(12.5, -7.25), preparations="pinned",
                          project=Project(name="New survey"), individualCount=3, scientificName="Fictus minor", identifiedBy="Roe, Rick")
        vial, event, said = sample.vial, sample.vial.event, sample.current
        self.assertEqual((event.country, event.coordinates, str(event.first_day)), ("Freedonia", (12.5, -7.25), "2019-06-01"))
        self.assertEqual((vial.preparations, vial.project.name, vial.is_public), ("pinned", "New survey", False))
        self.assertEqual((sample.individualCount, said.taxon, said.name.name, said.identifiedBy, said.is_current), (3, minor, "Fictus minor", "Roe, Rick", True))

    def test_who_added_it_and_when(self):
        sample = self.add(new_vial)
        self.assertEqual((sample.entered_by, sample.entered_on), ("ann", timezone.localdate()))
        self.assertEqual([(update.table, update.number, update.kind, update.by, update.values, update.load) for update in Update.objects.order_by("id")],
                         [("vial", sample.vial_id, "added", self.ann, {}, None), ("beetle", sample.pk, "added", self.ann, {}, None)])
        self.assertFalse(editing.can_go_back())

    def test_a_name_is_written_the_way_the_lab_does(self):
        for first, last, written in (("Jane", "Doe", "Doe, Jane"), ("Jane Doe", "", "Jane Doe"), ("", "Doe", "Doe"), ("", "", "ann")):
            self.ann.first_name, self.ann.last_name = first, last
            self.assertEqual(editing.name_of(self.ann), written)

    def test_not_before_the_switch_day(self):
        editing.go_back()
        self.assertRaises(Closed, self.add, new_vial)
        self.assertFalse(Vial.objects.exists() or Event.objects.exists())

    def test_who_and_when_say_nothing_without_what_it_is(self):
        self.add(new_vial, identifiedBy="Roe, Rick", dateIdentified="2020")
        self.assertFalse(Identification.objects.exists())
        for field in ("verbatimIdentification", "typeStatus", "identificationRemarks"):
            sample = self.add(new_vial, identifiedBy="Roe, Rick", **{field: "something"})
            self.assertEqual((sample.current.identifiedBy, sample.current.taxon), ("Roe, Rick", None), field)

    def test_the_owner_is_the_one_of_most_vials(self):
        self.assertEqual(new_vial().vial.rightsHolder, "")
        for number, (owner, collection) in enumerate((("A", "1"), ("A", "2"), ("B", "3"), ("B", "3"), ("", ""), ("", ""), ("", "")), 1):
            make_sample(vial=number, rightsHolder=owner, collectionCode=collection)
        vial = self.add(new_vial).vial
        self.assertEqual((vial.rightsHolder, vial.collectionCode), ("B", "3"))


class NumberTests(AddingCase):
    def numbers(self):
        return sorted(Vial.objects.exclude(number=None).values_list("number", flat=True))

    def test_the_next_free_one(self):
        self.assertEqual([self.add(new_vial).vial.number for _ in range(2)], [1, 2])
        make_sample(vial=None)
        make_sample(vial=40)
        self.assertEqual(self.add(new_vial).vial.number, 41)

    def test_the_one_that_is_on_the_vial_already(self):
        make_sample(vial=40)
        self.assertEqual(self.add(new_vial, number=7).vial.number, 7)
        self.assertRaises(Clash, self.add, new_vial, number=40)
        self.assertEqual(self.numbers(), [7, 40])

    def test_a_pin_has_none(self):
        self.assertIsNone(self.add(new_vial, number=None).vial.number)
        self.assertIsNone(self.add(new_vial, number=None).vial.number)

    def test_a_vial_gets_another_one(self):
        one, two, pin = make_sample(vial=1), make_sample(vial=2), make_sample(vial=None)
        self.assertRaises(Clash, editing.save_vial, one.vial_id, {"number": (1, 2)}, self.ann)
        for sample, was, wanted, becomes in ((one, 1, 9, 9), (pin, None, NEXT, 10), (two, 2, NEXT, 11), (one, 9, None, None), (two, 11, 1, 1)):
            self.assertEqual(editing.save_vial(sample.vial_id, {"number": (was, wanted)}, self.ann), 1)
            self.assertEqual(Vial.objects.get(pk=sample.vial_id).number, becomes)
            self.assertEqual(Update.objects.latest("id").values, {"number": [was, becomes]})


class OneLikeItTests(AddingCase):
    def test_it_is_from_the_same_event_and_kept_the_same_way(self):
        there = make_sample(vial=5, country="Freedonia", project="Old survey", species="Fictus minor", identifiedBy="Roe, Rick", dateIdentified="2020",
                            **IN_COMMON)
        new = self.like(there, scientificName="Alius unus", name="Alius unus")
        self.assertEqual((new.vial.event, Event.objects.count(), new.vial.number), (there.vial.event, 1, 6))
        self.assertEqual({field: getattr(new.vial, field) for field in IN_COMMON}, IN_COMMON)
        self.assertEqual((new.vial.project.name, new.current.identifiedBy, new.current.dateIdentified), ("Old survey", "Roe, Rick", "2020"))

    def test_what_is_about_one_vial_or_beetle_does_not_come_along(self):
        """Nobody would notice a wrong one."""
        own = {"fieldNumber": "EX-1", "labNotes": "on the left"}
        beetle = {"individualCount": 3, "sex": "3 f", "lifeStage": "adult", "occurrenceRemarks": "big", "associatedOccurrences": "7"}
        said = {"scientificName": "Fictus minor", "typeStatus": "Holotype", "verbatimIdentification": "F. minor", "identificationRemarks": "sure"}
        there = make_sample(vial=5, **own, **beetle, **said, identifiedBy="Roe, Rick")
        new = self.like(there)
        self.assertEqual([getattr(new.vial, field) for field in own], ["", ""])
        self.assertEqual([getattr(new, field) for field in beetle], [None, "", "", "", ""])
        self.assertIsNone(new.current)

    def test_another_day_is_another_event(self):
        there = make_sample(vial=5, country="Freedonia", **KNOWN)
        new = self.like(there, eventDate="2019-06-15")
        self.assertNotEqual(new.vial.event, there.vial.event)
        self.assertEqual((new.vial.event.locality, str(new.vial.event.first_day)), ("Old Mill", "2019-06-15"))
        self.assertEqual(Event.objects.get(pk=there.vial.event_id).eventDate, "2019-06-14")
        back = self.like(new, eventDate="2019-06-14")   # and this one says the same as the first
        self.assertEqual((back.vial.event, Event.objects.count()), (there.vial.event, 2))

    def test_a_pin_like_a_pin(self):
        self.assertIsNone(self.like(make_sample(vial=None)).vial.number)

    def test_as_public_as_that_one(self):
        today = timezone.now().date()
        for public_from, becomes in ((None, None), (LONG_AGO, today), (date(2020, 5, 6), today), (today + timedelta(days=9),) * 2):
            there = make_sample(vial=editing.highest() + 1, public_from=public_from)
            self.assertEqual(self.like(there).vial.public_from, becomes, public_from)

    def test_what_somebody_corrects_there_in_the_meantime(self):
        """The new one follows. When somebody filled in something else in the same field, they have to know."""
        there = make_sample(vial=5, country="Freedonia", eventDate="2019")
        editing.save_vial(there.vial_id, {"country": ("Freedonia", "Sylvania")}, self.ann)
        self.assertEqual(add(partial(new_vial, there.pk), {"eventDate": ("2019", "2020")}, self.ann).vial.event.country, "Sylvania")
        self.assertRaises(Clash, add, partial(new_vial, there.pk), {"country": ("Freedonia", "Osterlich")}, self.ann)
        self.assertEqual(Vial.objects.count(), 2)


class NewBeetleTests(AddingCase):
    def test_another_one_in_the_same_vial(self):
        there = make_sample(vial=5, sex="1 f", species="Fictus minor", identifiedBy="Roe, Rick")
        new = self.add(partial(new_beetle, there.pk), name="Alius unus", scientificName="Alius unus", individualCount=2)
        self.assertEqual((new.vial, new.individualCount, new.sex, new.entered_by), (there.vial, 2, "", "ann"))
        self.assertEqual((new.current.scientificName, new.current.identifiedBy), ("Alius unus", "Roe, Rick"))
        self.assertEqual((Vial.objects.count(), Sample.objects.get(pk=there.pk).current.scientificName), (1, "Fictus minor"))
        self.assertEqual([(update.table, update.number, update.kind) for update in Update.objects.all()], [("beetle", new.pk, "added")])


class OnceTests(AddingCase):
    def test_the_same_form_adds_one(self):
        key = uuid4()
        first = self.add(new_vial, once=key)
        with self.assertRaises(Again) as again:
            self.add(new_vial, once=key)
        self.assertEqual((again.exception.sample, again.exception.sample.vial.number, Sample.objects.count()), (first, 1, 1))
        self.add(new_vial, once=uuid4())
        self.add(partial(new_beetle, first.pk), once=uuid4())
        self.assertEqual(Sample.objects.count(), 3)
