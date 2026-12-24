"""A beetle that goes to another vial, one that is taken out, and one that is put back: what is updated, and what is written down."""
from django.test import TestCase

from . import editing
from .editing import NEXT, Clash, Closed, move, put_back, remove
from .models import Event, Sample, Update, Vial
from .testing import make_sample, person


class MovingCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.ann = person("ann@example.org")
        cls.one = make_sample(id=1, vial=5, country="Norway", locality="Old Mill", eventDate="2019-06-14", associatedTaxa="Pinus", preparations="ethanol",
                              labNotes="on the left", project="Survey")
        cls.two = make_sample(id=2, vial=5)
        cls.far = make_sample(id=3, vial=7, public=False, country="Chile", preparations="pinned", eventDate="2019-06-14")

    def setUp(self):
        editing.start(self.ann)

    def move(self, sample, to, **more):
        move(sample.pk, to, self.ann, seen=Sample.objects.get(pk=sample.pk).vial_id, **more)
        return Sample.objects.select_related("vial__event", "vial__project").get(pk=sample.pk)

    def assertUpdates(self, *expected):
        """In this order: (the table, the number, the kind, the values)."""
        self.assertEqual([(update.table, update.number, update.kind, update.values) for update in Update.objects.order_by("id")], list(expected))
        self.assertEqual(set(Update.objects.values_list("by", "load")), {(self.ann.pk, None)})


class MoveTests(MovingCase):
    def test_to_a_vial_that_is_there(self):
        moved = self.move(self.one, 7)
        self.assertEqual(moved.vial, self.far.vial)
        self.assertEqual((Vial.objects.count(), Event.objects.count(), list(Vial.objects.get(number=5).samples.all())), (2, 2, [self.two]))
        self.assertUpdates(
            ("beetle", 1, "updated", {   # with all that is different for this beetle now
                "vial": ["Vial 5", "Vial 7"], "country": ["Norway", "Chile"], "locality": ["Old Mill", ""], "associatedTaxa": ["Pinus", ""],
                "preparations": ["ethanol", "pinned"], "labNotes": ["on the left", ""], "project": ["Survey", None], "public_from": ["always", None]}),
            ("vial", self.one.vial_id, "updated", {"moved": ["Record 1", "Vial 7"]}))

    def test_to_a_new_vial(self):
        moved = self.move(self.one, NEXT, preparations="dry")
        vial = moved.vial
        self.assertEqual((vial.number, vial.event, vial.preparations), (8, self.one.vial.event, "dry"))
        self.assertEqual((vial.associatedTaxa, vial.labNotes, vial.project.name, vial.is_public), ("Pinus", "on the left", "Survey", True))
        self.assertEqual((Vial.objects.get(number=5).preparations, Vial.objects.count(), Event.objects.count()), ("ethanol", 3, 2))
        self.assertUpdates(("vial", vial.pk, "added", {}),
                           ("beetle", 1, "updated", {"vial": ["Vial 5", "Vial 8"], "preparations": ["ethanol", "dry"]}),
                           ("vial", self.one.vial_id, "updated", {"moved": ["Record 1", "Vial 8"]}))

    def test_out_of_the_vial(self):
        moved = self.move(self.one, None, preparations="pinned")
        self.assertEqual((moved.vial.number, moved.vial.event, moved.vial.preparations), (None, self.one.vial.event, "pinned"))
        self.assertEqual(Update.objects.get(number=self.one.vial_id, table="vial").values, {"moved": ["Record 1", "Not in a vial"]})

    def test_what_happened_to_a_pin_goes_along(self):
        """Nothing is left of the pin afterwards. What was written about it is with the beetle."""
        pin = make_sample(id=4, country="Peru", associatedTaxa="Picea", eventDate="2019-06-14")
        editing.save_vial(pin.vial_id, {"storageLocation": ("", "Box 1")}, self.ann)
        moved = self.move(pin, 7)
        self.assertEqual(moved.vial, self.far.vial)
        self.assertFalse(Vial.objects.filter(pk=pin.vial_id).exists() or Event.objects.filter(pk=pin.vial.event_id).exists())
        self.assertUpdates(
            ("beetle", 4, "updated", {"storageLocation": ["", "Box 1"]}),
            ("beetle", 4, "updated", {
                "vial": ["Not in a vial", "Vial 7"], "country": ["Peru", "Chile"], "associatedTaxa": ["Picea", ""], "storageLocation": ["Box 1", ""],
                "preparations": ["", "pinned"], "public_from": ["always", None]}))

    def test_a_pin_that_was_added_here(self):
        pin = editing.add(editing.new_vial, {"number": (NEXT, None)}, self.ann)
        self.move(pin, 7)
        self.assertEqual(list(Update.objects.filter(table="beetle", number=pin.pk).order_by("id").values_list("kind", flat=True)), ["added", "updated"])

    def test_a_pin_with_more_on_it(self):
        """Nobody can make one, but should there be one, the others stay where they are."""
        pin, other = make_sample(id=4), make_sample(id=5)
        Sample.objects.filter(pk=other.pk).update(vial=pin.vial)
        self.move(pin, 7)
        self.assertEqual(Sample.objects.get(pk=other.pk).vial, pin.vial)

    def test_the_event_of_a_pin_stays_when_it_has_more(self):
        pin, other = make_sample(id=4, country="Peru"), make_sample(id=5)
        Vial.objects.filter(pk=other.vial_id).update(event=pin.vial.event)
        self.move(pin, 7)
        self.assertEqual(Sample.objects.get(pk=5).vial.event, pin.vial.event)
        self.assertEqual(self.move(other, NEXT).vial.event.country, "Peru")

    def test_the_number_of_an_empty_vial_is_never_used_again(self):
        self.move(self.far, 5)
        self.assertFalse(Vial.objects.get(number=7).samples.exists())
        self.assertEqual(self.move(self.one, NEXT).vial.number, 8)
        self.assertTrue(editing.is_taken(7, self.one.vial))

    def test_it_is_not_where_they_saw_it(self):
        self.move(self.one, 7)
        for to in (5, NEXT, None):
            with self.assertRaises(Clash):
                move(1, to, self.ann, seen=self.one.vial_id)
        self.assertEqual((Sample.objects.get(pk=1).vial, Vial.objects.count(), Update.objects.count()), (self.far.vial, 2, 2))

    def test_there_is_no_such_vial(self):
        with self.assertRaises(Clash):
            self.move(self.one, 6)
        self.assertEqual((Sample.objects.get(pk=1).vial_id, Update.objects.count()), (self.one.vial_id, 0))


class RemoveTests(MovingCase):
    def test_out_and_back(self):
        before = Sample.objects.values().get(pk=1)
        remove(1, "Entered twice", self.ann)
        remove(1, "Once more", self.ann)   # somebody else had the page open as well
        self.assertIsNotNone(Sample.objects.get(pk=1).gone_since)
        self.assertEqual(list(Sample.objects.filter(gone_since=None).values_list("pk", flat=True)), [2, 3])
        self.assertEqual([put_back(1, self.ann), put_back(1, self.ann), put_back(2, self.ann)], [True, False, False])
        self.assertEqual(Sample.objects.values().get(pk=1), before)
        self.assertUpdates(("beetle", 1, "gone", {}), ("beetle", 1, "back", {}))
        self.assertEqual(list(Update.objects.order_by("id").values_list("why", flat=True)), ["Entered twice", ""])

    def test_its_numbers_are_never_used_again(self):
        remove(3, "Lost", self.ann)
        new = editing.add(editing.new_vial, {}, self.ann)
        self.assertEqual((new.vial.number, new.pk > 3), (8, True))

    def test_one_that_was_removed_is_not_moved(self):
        remove(1, "Lost", self.ann)
        with self.assertRaises(Clash):
            self.move(self.one, 7)
        self.assertEqual(Sample.objects.get(pk=1).vial_id, self.one.vial_id)

    def test_not_before_the_switch_day(self):
        editing.go_back()
        for do in (lambda: self.move(self.one, 7), lambda: remove(1, "Lost", self.ann), lambda: put_back(1, self.ann)):
            with self.assertRaises(Closed):
                do()
        self.assertFalse(Update.objects.exists() or Sample.objects.exclude(gone_since=None).exists())
