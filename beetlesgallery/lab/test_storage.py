"""The list of places where vials are kept (storage.py): what it makes of texts and numbers, and how it is updated."""
from random import Random

from django.db import IntegrityError, transaction
from django.test import SimpleTestCase, TestCase

from . import shown, storage
from .models import Sample, StorageNumbers, StoragePlace, Update, Vial
from .storage import NOTES, NUMBERS, WAY, Places, Unreadable, read_numbers
from .testing import make_sample, person


class NumbersTests(SimpleTestCase):
    def test_people_write_them_in_many_ways(self):
        for text, found in {
                "1201 to 1300": [[1201, 1300]], "1201-1300": [[1201, 1300]], "1201 – 1300": [[1201, 1300]], "1350": [[1350, 1350]],
                "Vials 1201 to 1300": [[1201, 1300]], "vial 12": [[12, 12]], "#12": [[12, 12]], "1 through 50, 60 and 70": [[1, 50], [60, 60], [70, 70]],
                "1 to 50; 51 to 100": [[1, 100]], "60, 1 to 50": [[1, 50], [60, 60]], "5 to 9, 7 to 20": [[5, 20]], "3\n4\n5": [[3, 5]], "7 - 7": [[7, 7]],
                "": [], "  ": [], ",": []}.items():
            with self.subTest(text=text):
                self.assertEqual(read_numbers(text), found)

    def test_what_is_no_number_is_said(self):
        for text, why in {"all": "“all”", "12 to": "“12 to”", "0 to 5": "lowest", "9 to 5": "lower than the first", "1,201 to 1,300": "one number",
                          "box 3": "“box 3”", "1.5": "“1.5”", "1234567890": "“1234567890”"}.items():
            with self.subTest(text=text), self.assertRaisesRegex(Unreadable, why):
                read_numbers(text)

    def test_what_is_shown_can_be_read_again(self):
        for ranges in ([], [[1, 1]], [[1, 2]], [[1, 2], [5, 5], [8, 30]], [[n, n] for n in range(1, 60, 2)]):
            with self.subTest(ranges=ranges):
                self.assertEqual(read_numbers(storage.in_words(ranges)), ranges)

    def test_how_many_there_are(self):
        self.assertEqual(storage.how_many([[1, 50], [60, 60]]), 51)

    def test_what_is_in_both_and_what_is_only_in_the_one(self):
        """The same as with the numbers one by one, for boxes with vials from all over."""
        some = Random(7)
        for _ in range(300):
            one, other = (storage.joined([number, number + some.randrange(5)] for number in some.sample(range(1, 90), some.randrange(14))) for _ in range(2))
            with self.subTest(one=one, other=other):
                self.assertEqual(storage.in_both(one, other), shown.in_ranges(shown.of_ranges(one) & shown.of_ranges(other)))
                self.assertEqual(storage.without(one, other), shown.in_ranges(shown.of_ranges(one) - shown.of_ranges(other)))


class ListCase(TestCase):
    """Two rooms: Freezer 1 and Freezer 2 in the one, with boxes that have vials by their numbers, and a museum."""

    @classmethod
    def setUpTestData(cls):
        cls.ann = person("ann")
        storage.add({"Lab > Freezer 1 > Box 1": [[1, 100]], "Lab > Freezer 1 > Box 2": [[101, 200]], "Lab > Freezer 2 > Box 1": [[201, 300]],
                     "Lab > Freezer 2 > Box 10": (), "Museum of Nowhere": ()}, cls.ann)

    def at(self, way):
        found = Places().called(way)
        self.assertIsNotNone(found, way)
        return found


class ReadingTheListTests(ListCase):
    def test_each_place_comes_before_what_is_in_it(self):
        self.assertEqual([place.way for place in Places().all.values()], [
            "Lab", "Lab > Freezer 1", "Lab > Freezer 1 > Box 1", "Lab > Freezer 1 > Box 2", "Lab > Freezer 2", "Lab > Freezer 2 > Box 1",
            "Lab > Freezer 2 > Box 10", "Museum of Nowhere"])

    def test_two_comes_before_ten(self):
        storage.keep(["Lab > Freezer 2 > Box 9", "Lab > Freezer 2 > Box 11"], self.ann)
        self.assertEqual([place.name for place in Places().all.values() if place.way.startswith("Lab > Freezer 2 > ")], ["Box 1", "Box 9", "Box 10", "Box 11"])

    def test_it_takes_two_queries(self):
        with self.assertNumQueries(2):
            Places()

    def test_only_the_whole_way_is_a_place_for_a_vial(self):
        there = Places()
        self.assertEqual(there.called("lab>freezer 2 >  BOX 1").way, "Lab > Freezer 2 > Box 1")
        for text in ("Box 10", "Freezer 2 > Box 10", "Lab > Freezer 3", ""):
            self.assertIsNone(there.called(text), text)

    def test_a_number_is_in_a_box(self):
        there = Places()
        for number, way in {1: "Lab > Freezer 1 > Box 1", 100: "Lab > Freezer 1 > Box 1", 101: "Lab > Freezer 1 > Box 2", 300: "Lab > Freezer 2 > Box 1"}.items():
            self.assertEqual(there.with_number(number).way, way)
        for number in (0, 301, None, "next"):
            self.assertIsNone(there.with_number(number))

    def test_which_places_have_some_of_these_numbers(self):
        there, one, two, three = Places(), "Lab > Freezer 1 > Box 1", "Lab > Freezer 1 > Box 2", "Lab > Freezer 2 > Box 1"
        for ranges, found in (([[90, 110]], {one: [[90, 100]], two: [[101, 110]]}), ([[1, 1], [3, 4], [250, 900]], {one: [[1, 1], [3, 4]], three: [[250, 300]]}),
                              ([[1, 999]], {one: [[1, 100]], two: [[101, 200]], three: [[201, 300]]}), ([[301, 400]], {}), ([], {})):
            with self.subTest(ranges=ranges):
                self.assertEqual({place.way: its for place, its in there.with_some_of(ranges)}, found)
        self.assertEqual([place.way for place, _ in there.with_some_of([[90, 110]], but=self.at(one).pk)], [two])

    def test_the_way_to_a_place_has_to_fit_in_what_a_vial_says(self):
        for text, more, said in (("x" * 100, 0, ""), ("x" * 101, 0, "That is too long for a name."), (" > ".join(["x" * 100] * 4), 0, ""), (" > ".join(["x" * 100] * 5), 0, "500 letters"),
                                 ("Lab", 497, ""), ("Lab", 498, "500 letters"), ("", 0, "")):
            with self.subTest(text=text, more=more):
                self.assertIn(said, storage.too_long(text, more)) if said else self.assertEqual(storage.too_long(text, more), "")

    def test_where_a_vial_is(self):
        there = Places()
        for number, text, way in (
                (5, "", "Lab > Freezer 1 > Box 1"),                                # its number says it
                (5, "Museum of Nowhere", "Museum of Nowhere"),                     # it says so itself
                (5, "Lab > Freezer 2 > Box 10", "Lab > Freezer 2 > Box 10"),
                (5, "Lab", "Lab > Freezer 1 > Box 1"),                             # that is where the box is
                (5, "Lab > Freezer 2", "Lab > Freezer 2"),                         # and that is not
                (999, "Lab", "Lab"), (None, "Lab", "Lab"), (999, "", None), (None, "", None), (5, "Somewhere else", None)):
            with self.subTest(number=number, text=text):
                found = there.where(number, text)
                self.assertEqual(found and found.way, way)

    def test_what_somebody_can_mean(self):
        there = Places()
        for text, ways in {
                "box 10": ["Lab > Freezer 2 > Box 10"], "Freezer 2 > box 1": ["Lab > Freezer 2 > Box 1"],
                "Box 1": ["Lab > Freezer 1 > Box 1", "Lab > Freezer 2 > Box 1"], "Museum of Nowhere": ["Museum of Nowhere"],
                "Freezer 2 > Box 11": ["Lab > Freezer 2 > Box 11"],                # a new one in a place that is there
                "Freezer 2 > Shelf 1 > Box 3": ["Lab > Freezer 2 > Shelf 1 > Box 3"], "Elsewhere > Room 2": ["Elsewhere > Room 2"], "": [], " > ": [],
                "Freezer 2 -> Box 10": ["Lab > Freezer 2 > Box 10"], "Freezer 2 → Box 10": ["Lab > Freezer 2 > Box 10"]}.items():
            with self.subTest(text=text):
                self.assertEqual(there.meant(text), ways)

    def test_something_that_others_wrote_is_written_the_same_way_again(self):
        make_sample(vial=900, storageLocation="Institute of Examples")
        self.assertEqual(Places().meant("institute of  examples"), ["Institute of Examples"])

    def test_looking_for_a_place(self):
        there = Places()
        for text, ways in {
                "150": ["Lab > Freezer 1 > Box 2"], "vial 150": ["Lab > Freezer 1 > Box 2"], "box freezer 2": [
                    "Lab > Freezer 1 > Box 2", "Lab > Freezer 2 > Box 1", "Lab > Freezer 2 > Box 10"],
                "box 1": ["Lab > Freezer 1 > Box 1", "Lab > Freezer 2 > Box 1", "Lab > Freezer 1 > Box 2", "Lab > Freezer 2 > Box 10"],   # those first
                "10": ["Lab > Freezer 1 > Box 1", "Lab > Freezer 2 > Box 10"], "NOWHERE": ["Museum of Nowhere"], "": [], "999": []}.items():
            with self.subTest(text=text):
                self.assertEqual([place.way for place in there.find(text)], ways)

    def test_what_is_nearly_the_same(self):
        make_sample(vial=900, storageLocation="Institute of Examples")
        there = Places()
        for text, offers in {
                "Museum of Nowhre": ["Museum of Nowhere"], "Lab > Box 2": ["Lab > Freezer 1 > Box 2"], "Lab > Frezer 2": ["Lab > Freezer 2"],
                "Lab > Frezer 2 > Box 10": ["Lab > Freezer 2 > Box 10"], "Freezer 2, Box 10": ["Lab > Freezer 2 > Box 10"],
                "Box 10, Freezer 2": ["Lab > Freezer 2 > Box 10"], "Freezer 2 / Box 12": ["Lab > Freezer 2 > Box 12"],
                "Institute of Exampels": ["Institute of Examples"], "Lab > Freezer 3": [], "Lab > Freezer 2 > Box 2": [], "Somewhere else": [],
                "Museum of Nowhere B": []}.items():
            with self.subTest(text=text):
                self.assertEqual(there.nearly(text), offers)

    def test_the_next_one(self):
        storage.add({"Drawer 08": [[1000, 1009]], "Drawer 09": [[1010, 1010]], "Shelf B": [[1020, 1029]], "Rack 1 left": ()}, self.ann)
        there = Places()
        for way, name, inside, numbers in (
                ("Lab > Freezer 1 > Box 1", "Box 3", "Lab > Freezer 1", [[301, 400]]),    # Box 2 is there, and so are the numbers up to 300
                ("Lab > Freezer 1 > Box 2", "Box 3", "Lab > Freezer 1", [[301, 400]]),
                ("Lab > Freezer 2 > Box 1", "Box 2", "Lab > Freezer 2", [[301, 400]]), ("Lab > Freezer 2 > Box 10", "Box 11", "Lab > Freezer 2", []),
                ("Drawer 08", "Drawer 10", "", [[1030, 1039]]), ("Drawer 09", "Drawer 10", "", []), ("Shelf B", "", "", [[1030, 1039]]), ("Rack 1 left", "Rack 2 left", "", [])):
            with self.subTest(way=way):
                self.assertEqual(there.next_after(there.called(way)), {"name": name, "inside": inside, "numbers": numbers})

    def test_the_next_one_when_the_boxes_of_all_freezers_are_numbered_in_one_row(self):
        storage.add({"Annex > Rack 1 > Case 1": [[1000, 1049]], "Annex > Rack 1 > Case 2": [[1050, 1099]], "Annex > Rack 2 > Case 3": [[1100, 1149]]}, self.ann)
        there = Places()
        for way, inside in (("Annex > Rack 1 > Case 1", "Annex > Rack 1"), ("Annex > Rack 2 > Case 3", "Annex > Rack 2")):
            with self.subTest(way=way):
                self.assertEqual(there.next_after(there.called(way)), {"name": "Case 4", "inside": inside, "numbers": [[1150, 1199]]})


class UpdatingTheListTests(ListCase):
    def updates(self, place):
        return [(update.kind, update.values, update.why) for update in Update.objects.filter(table=Update.STORAGE, number=place.pk).order_by("pk")]

    def test_what_it_is_in_comes_along(self):
        new = storage.add({"Annex > Cabinet > Drawer 3": [[500, 510]]}, self.ann, notes="Key in the office")
        self.assertEqual([StoragePlace.objects.get(pk=pk).name for pk in new], ["Annex", "Cabinet", "Drawer 3"])
        self.assertEqual(self.updates(self.at("Annex")), [("added", {WAY: ["", "Annex"]}, "")])
        self.assertEqual(self.updates(self.at("Annex > Cabinet > Drawer 3")), [
            ("added", {WAY: ["", "Annex > Cabinet > Drawer 3"], NUMBERS: ["", "500 to 510"], NOTES: ["", "Key in the office"]}, "")])

    def test_what_is_there_stays_as_it_is(self):
        self.assertEqual(storage.keep(["lab > freezer 2", "Museum of Nowhere", ""], self.ann), [])
        self.assertEqual(StoragePlace.objects.count(), 8)

    def test_another_name(self):
        for vial, text in ((1000, "Lab > Freezer 2 > Box 10"), (1001, "lab > Freezer 2"), (1002, "Museum of Nowhere"), (1003, "")):
            make_sample(vial=vial, storageLocation=text)
        freezer = self.at("Lab > Freezer 2")
        count = storage.save(freezer.pk, self.ann, name="Freezer B", inside=freezer.inside_id, ranges=[], notes="")
        self.assertEqual(count, 2)
        self.assertEqual(dict(Vial.objects.values_list("number", "storageLocation")), {
            1000: "Lab > Freezer B > Box 10", 1001: "Lab > Freezer B", 1002: "Museum of Nowhere", 1003: ""})
        self.assertEqual(self.updates(freezer)[-1], ("updated", {WAY: ["Lab > Freezer 2", "Lab > Freezer B"]}, ""))
        its = Update.objects.get(table=Update.VIAL, number=Vial.objects.get(number=1000).pk)
        self.assertEqual((its.values, its.why, its.by), ({"storageLocation": ["Lab > Freezer 2 > Box 10", "Lab > Freezer B > Box 10"]},
                                                         "The place was renamed or moved", self.ann))

    def test_to_another_place(self):
        make_sample(vial=1000, storageLocation="Lab > Freezer 2 > Box 10")
        box = self.at("Lab > Freezer 2 > Box 10")
        storage.save(box.pk, self.ann, name=box.name, inside=self.at("Lab > Freezer 1").pk, ranges=[], notes="")
        self.assertEqual(Vial.objects.get(number=1000).storageLocation, "Lab > Freezer 1 > Box 10")

    def test_not_into_itself(self):
        lab, freezer = self.at("Lab"), self.at("Lab > Freezer 2")
        for inside in (lab.pk, freezer.pk):
            with self.subTest(inside=inside), self.assertRaises(ValueError):
                storage.save(lab.pk, self.ann, name="Lab", inside=inside, ranges=[], notes="")
        with self.assertRaises(storage.Gone):
            storage.save(lab.pk, self.ann, name="Lab", inside=freezer.pk + 999, ranges=[], notes="")
        self.assertEqual(Places().one(lab.pk).way, "Lab")

    def test_other_numbers(self):
        box = self.at("Lab > Freezer 1 > Box 1")
        self.assertEqual(storage.save(box.pk, self.ann, name=box.name, inside=box.inside_id, ranges=[[1, 90], [400, 410]], notes=""), 0)
        self.assertEqual(self.at(box.way).ranges, [[1, 90], [400, 410]])
        self.assertEqual(self.updates(box)[-1], ("updated", {NUMBERS: ["1 to 100", "1 to 90 and 400 to 410"]}, ""))

    def test_the_database_lets_no_number_be_in_two_places(self):
        museum = self.at("Museum of Nowhere")
        for first, last in ((100, 100), (1, 300), (200, 201), (50, 60), (1000, 999), (0, 0)):
            with self.subTest(first=first, last=last), self.assertRaises(IntegrityError), transaction.atomic():
                StorageNumbers.objects.create(place_id=museum.pk, first=first, last=last)
        StorageNumbers.objects.create(place_id=museum.pk, first=301, last=301)

    def test_numbers_that_another_place_has(self):
        """They come along, and both places say what happened."""
        one, other = self.at("Lab > Freezer 1 > Box 1"), self.at("Lab > Freezer 1 > Box 2")
        storage.save(other.pk, self.ann, name=other.name, inside=other.inside_id, ranges=[[41, 50], [101, 200]], notes="")
        self.assertEqual((self.at(one.way).ranges, self.at(other.way).ranges), ([[1, 40], [51, 100]], [[41, 50], [101, 200]]))
        self.assertEqual(self.updates(one)[-1], ("updated", {NUMBERS: ["1 to 100", "1 to 40 and 51 to 100"]}, "These vials belong in another place now"))
        self.assertEqual(self.updates(other)[-1], ("updated", {NUMBERS: ["101 to 200", "41 to 50 and 101 to 200"]}, ""))
        storage.add({"Lab > Shelf 1": [[1, 300]]}, self.ann)
        self.assertEqual([place.way for place in Places().all.values() if place.ranges], ["Lab > Shelf 1"])

    def test_the_database_lets_no_place_be_there_twice(self):
        for name, inside in (("museum of nowhere", None), ("FREEZER 1", self.at("Lab").pk), ("", None), ("Box > 1", None)):
            with self.subTest(name=name), self.assertRaises(IntegrityError), transaction.atomic():
                StoragePlace.objects.create(name=name, inside_id=inside)

    def test_two_names_of_one_place(self):
        storage.keep(["MoN"], self.ann)
        one, other = self.at("MoN"), self.at("Museum of Nowhere")
        storage.save(one.pk, self.ann, name="MoN", inside=None, ranges=[[2000, 2005]], notes="Ask for Jane")
        make_sample(vial=1000, storageLocation="MoN")
        self.assertEqual(storage.join(one.pk, other.pk, self.ann), 1)
        self.assertIsNone(Places().called("MoN"))
        now = self.at("Museum of Nowhere")
        self.assertEqual((now.pk, now.ranges, now.notes), (other.pk, [[2000, 2005]], "Ask for Jane"))
        self.assertEqual(Vial.objects.get(number=1000).storageLocation, "Museum of Nowhere")
        self.assertEqual(self.updates(one)[-1], ("gone", {WAY: ["MoN", ""], NUMBERS: ["2000 to 2005", ""], NOTES: ["Ask for Jane", ""]},
                                                 "It is the same as Museum of Nowhere"))
        self.assertEqual(self.updates(other)[-1], ("updated", {NUMBERS: ["", "2000 to 2005"], NOTES: ["", "Ask for Jane"]}, "MoN is the same"))

    def test_off_the_list(self):
        make_sample(vial=1000, storageLocation="Lab > Freezer 2")
        freezer, box = self.at("Lab > Freezer 2"), self.at("Lab > Freezer 2 > Box 1")
        self.assertEqual(storage.remove(freezer.pk, self.ann), 3)
        self.assertEqual([place.way for place in Places().all.values()], ["Lab", "Lab > Freezer 1", "Lab > Freezer 1 > Box 1", "Lab > Freezer 1 > Box 2", "Museum of Nowhere"])
        self.assertIsNone(Places().with_number(201))
        self.assertEqual(Vial.objects.get(number=1000).storageLocation, "Lab > Freezer 2")   # nobody loses what it says
        self.assertEqual(self.updates(box)[-1], ("gone", {WAY: ["Lab > Freezer 2 > Box 1", ""], NUMBERS: ["201 to 300", ""]}, ""))

    def test_what_came_with_a_table_goes_with_it(self):
        new = storage.keep(["Room 9 > Shelf 1", "Room 9 > Shelf 2", "Room 10", "Room 11"], self.ann)
        make_sample(vial=1000, storageLocation="Room 9 > Shelf 1")
        storage.save(self.at("Room 11").pk, self.ann, name="Room 11", inside=None, ranges=[], notes="Ask first")
        storage.take_back(new, self.ann, "Undone: table.xlsx")
        ways = [place.way for place in Places().all.values()]
        self.assertEqual([way for way in ways if way.startswith("Room")], ["Room 9", "Room 9 > Shelf 1", "Room 11"])
        self.assertEqual(len(ways), 8 + 3)


class CountingTests(ListCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.samples = {name: make_sample(**said) for name, said in {
            "in box 1": {"vial": 5}, "with it": {"vial": 5}, "says the lab": {"vial": 6, "storageLocation": "Lab"}, "away": {"vial": 7, "storageLocation": "Museum of Nowhere"},
            "no number in a box": {"vial": 950}, "a pin": {}, "a pin there": {"storageLocation": "Museum of Nowhere"}, "in the lab": {"vial": 951, "storageLocation": "Lab"},
            "unknown": {"vial": 8, "storageLocation": "Somewhere, 2015"}, "in box 10": {"vial": 9, "storageLocation": "Lab > Freezer 2 > Box 10"}}.items()}

    def test_how_many_are_where(self):
        here, others, nowhere = storage.count(Sample.objects.all())
        ways = {place.way: here[pk] for pk, place in Places().all.items() if here[pk]}
        self.assertEqual(ways, {"Lab": 5, "Lab > Freezer 1": 3, "Lab > Freezer 1 > Box 1": 3, "Lab > Freezer 2": 1, "Lab > Freezer 2 > Box 10": 1, "Museum of Nowhere": 2})
        self.assertEqual((others, nowhere), ({"Somewhere, 2015": 1}, 2))

    def test_finding_them(self):
        for text, names in {
                "Lab": ("in box 1", "with it", "says the lab", "in the lab", "in box 10"), "lab > freezer 1": ("in box 1", "with it", "says the lab"),
                "Box 1": ("in box 1", "with it", "says the lab"), "Freezer 1 > Box 2": (), "Museum of Nowhere": ("away", "a pin there"), "nowhere": ("away", "a pin there"),
                "somewhere, 2015": ("unknown",), "2015": ("unknown",), storage.NOT_YET: ("no number in a box", "a pin"), "no PLACE yet": ("no number in a box", "a pin"),
                "xyz": (), "Box": ("in box 1", "with it", "says the lab", "in box 10")}.items():
            with self.subTest(text=text):
                found = {*Sample.objects.filter(storage.samples_at(text)).values_list("pk", flat=True)}
                self.assertEqual({name for name, sample in self.samples.items() if sample.pk in found}, {*names})

    def test_a_box_with_vials_from_all_over(self):
        """All of one species, for example. The database gets one list of their numbers, and not a question about each."""
        storage.add({"Shelf > Box A": [[number, number] for number in range(8, 3000, 2)], "Shelf > Box B": [[3001, 4000]]}, self.ann)
        for sample, number in (("more", 2998), ("other", 2999), ("last", 4000)):
            self.samples[sample] = make_sample(vial=number)
        there = Places()
        for way, names in {"Shelf > Box A": {"no number in a box", "more"}, "Shelf > Box B": {"last"}, "Shelf": {"no number in a box", "more", "last"}}.items():
            with self.subTest(way=way):
                found = Sample.objects.filter(storage.samples_in(there, there.called(way)))
                self.assertEqual({name for name, sample in self.samples.items() if sample in found}, names)
                self.assertLess(str(found.query).count(" OR "), 5)

    def test_right_there_and_not_in_something_in_it(self):
        for way, names in {
                "Lab": ("in the lab",), "Lab > Freezer 1": (), "Lab > Freezer 1 > Box 1": ("in box 1", "with it", "says the lab"), "Lab > Freezer 2": (),
                "Lab > Freezer 2 > Box 10": ("in box 10",), "Museum of Nowhere": ("away", "a pin there")}.items():
            with self.subTest(way=way):
                there = Places()
                found = {*Sample.objects.filter(storage.samples_right_at(there, there.called(way))).values_list("pk", flat=True)}
                self.assertEqual({name for name, sample in self.samples.items() if sample.pk in found}, {*names})

    def test_the_list_and_each_sample_say_the_same(self):
        """Whatever a vial says and whatever number it has: where() finds the one place, and the filters find the sample there."""
        there = Places()
        for place in there.all.values():
            right_here = {*Sample.objects.filter(storage.samples_right_at(there, place)).values_list("pk", flat=True)}
            in_it = {*Sample.objects.filter(storage.samples_in(there, place)).values_list("pk", flat=True)}
            at = {sample.pk: there.where(sample.vial.number, sample.vial.storageLocation) for sample in Sample.objects.select_related("vial")}
            self.assertEqual(right_here, {pk for pk, its in at.items() if its is place}, place.way)
            self.assertEqual(in_it, {pk for pk, its in at.items() if its and place.pk in its.within}, place.way)

    def test_what_to_choose_from(self):
        self.assertEqual(storage.to_choose_from()[-2:], ["Museum of Nowhere", "Somewhere, 2015"])
