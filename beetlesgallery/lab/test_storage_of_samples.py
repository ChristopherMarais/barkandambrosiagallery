"""Where a vial is, wherever samples are read, written, filtered, downloaded or loaded: in the forms, in tables and after Undo (storage.py)."""
import re
from html import unescape

from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from beetlesgallery.beetles_app.areas import SAMPLES_BROWSE, SAMPLES_EDIT, SAMPLES_PRIVATE
from beetlesgallery.beetles_app.testing import PageBehaviourCase

from . import loading, storage, undoing
from .models import Sample, Update, Vial
from .storage import Places
from .test_add_pages import AddPageCase
from .test_add_tables import HEADINGS, AddCase
from .test_edit_pages import EditPageCase
from .test_edit_tables import MINOR, TableCase
from .test_light_pages import words
from .testing import make_sample, person

BOXES = {"Lab > Freezer 1 > Box 1": [[1, 100]], "Lab > Freezer 1 > Box 2": [[101, 200]], "Lab > Freezer 2 > Box 1": (), "Museum of Nowhere": ()}
AT = "storageLocation"


def ways():
    return [place.way for place in Places().all.values()]


class VialFormTests(EditPageCase):
    def setUp(self):
        super().setUp()
        storage.add(BOXES, self.ann)
        self.sample = make_sample(vial=5)

    def type(self, text):
        self.open("samples_edit_vial", self.sample)
        self.send(**{AT: text})

    def now(self):
        return Vial.objects.get(number=5).storageLocation

    def test_the_box_of_its_number(self):
        self.open("samples_edit_vial", self.sample)
        self.assertContains(self.page, "By its number: Lab &gt; Freezer 1 &gt; Box 1")
        self.open("samples_edit_vial", make_sample(vial=950))
        self.assertNotContains(self.page, "By its number")

    def test_the_end_of_the_way_is_enough(self):
        for text, way in (("freezer 2", "Lab > Freezer 2"), ("Freezer 2 > box 1", "Lab > Freezer 2 > Box 1"), ("museum of nowhere", "Museum of Nowhere"), ("", "")):
            with self.subTest(text=text):
                self.type(text)
                self.assertSaved()
                self.assertEqual(self.now(), way)
        self.assertEqual(len(ways()), 7)

    def test_a_name_that_two_boxes_have(self):
        self.type("box 1")
        self.assertEqual(self.problems(), {AT: "There are 2 places with this name."})
        self.assertEqual(self.offers(AT), ["Lab > Freezer 1 > Box 1", "Lab > Freezer 2 > Box 1"])
        self.take(AT, "Lab > Freezer 2 > Box 1")
        self.send()
        self.assertSaved()
        self.assertEqual(self.now(), "Lab > Freezer 2 > Box 1")

    def test_a_new_box_comes_on_the_list_right_here(self):
        self.type("Freezer 2 > Box 7")
        self.assertEqual(self.problems(), {AT: "This place is new, and goes on the list."})
        self.assertNotIn("Lab > Freezer 2 > Box 7", ways())
        self.send()
        self.assertSaved()
        self.assertEqual(self.now(), "Lab > Freezer 2 > Box 7")
        self.assertIn("Lab > Freezer 2 > Box 7", ways())
        new = Update.objects.get(table=Update.STORAGE, number=Places().called(self.now()).pk)
        self.assertEqual((new.by, new.kind, new.load), (self.ann, "added", None))

    def test_nearly_the_same_name(self):
        for text, offers in (("Museum of Nowere", ["Museum of Nowhere"]), ("Freezer 1, Box 2", ["Lab > Freezer 1 > Box 2"]), ("Lab > Box 2", ["Lab > Freezer 1 > Box 2"])):
            with self.subTest(text=text):
                self.type(text)
                self.assertEqual((self.problems(), self.offers(AT)), ({AT: "This place is new, and goes on the list."}, offers))

    def test_what_others_wrote_is_no_question(self):
        """All the same it comes on the list, now that somebody has chosen it."""
        make_sample(vial=6, **{AT: "Institute of Examples"})
        self.type("institute of examples")
        self.assertSaved()
        self.assertEqual(self.now(), "Institute of Examples")
        self.assertIn("Institute of Examples", ways())

    def test_what_nobody_touched_stays_off_the_list(self):
        """A copy of the lab's database says many things there, like a day."""
        Vial.objects.filter(number=5).update(**{AT: "2015-07-11"})
        self.open("samples_edit_vial", self.sample)
        self.send(preparations="Ethanol")
        self.assertSaved()
        self.assertEqual((self.now(), len(ways())), ("2015-07-11", 7))

    def test_a_name_that_is_too_long(self):
        self.type("x" * 101)
        self.assertEqual(self.problems(), {AT: "That is too long for a name."})

    def test_what_to_choose_from(self):
        make_sample(vial=6, **{AT: "Institute of Examples"})
        self.assertEqual(self.client.get(reverse("samples_written"), {"field": AT}).json(), [
            "Lab", "Lab > Freezer 1", "Lab > Freezer 1 > Box 1", "Lab > Freezer 1 > Box 2", "Lab > Freezer 2", "Lab > Freezer 2 > Box 1", "Museum of Nowhere", "Institute of Examples"])
        self.assertEqual(self.client.get(reverse("samples_written"), {"field": "inside"}).json()[-1], "Museum of Nowhere")

    def test_the_place_of_all_vials_of_an_event(self):
        """Where a vial is, is never about the other vials from the same event."""
        other = make_sample(vial=6)
        Vial.objects.filter(number=6).update(event=self.sample.vial.event)
        self.type("Museum of Nowhere")
        self.assertSaved()
        self.assertEqual(Vial.objects.get(pk=other.vial_id).storageLocation, "")


class NewVialTests(AddPageCase):
    def setUp(self):
        super().setUp()
        storage.add(BOXES, self.ann)
        make_sample(vial=98, **{AT: "Museum of Nowhere"})

    def add(self, **typed):
        self.add_page()
        self.send(**typed)
        if self.page.status_code == 200:   # what is still empty
            self.send()
        self.assertEqual(self.page.status_code, 302)
        return self.told()[0]

    def test_it_says_in_which_box_it_goes(self):
        self.assertIn("It belongs in Lab > Freezer 1 > Box 1.", self.add(scientificName="Fictus minor"))
        self.assertNotIn("It belongs in", self.add(scientificName="Fictus minor", numbered="this", number="950"))
        self.assertNotIn("It belongs in", self.add(scientificName="Fictus minor", numbered="this", number="120", **{AT: "Museum of Nowhere"}))

    def test_a_box_that_is_new(self):
        self.add(scientificName="Fictus minor", **{AT: "Freezer 2 > Box 9"})
        self.assertEqual(Vial.objects.get(number=99).storageLocation, "Lab > Freezer 2 > Box 9")
        self.assertIn("Lab > Freezer 2 > Box 9", ways())

    def test_one_like_this_is_at_the_same_place(self):
        self.add_page(like=Sample.objects.get(vial__number=98))
        self.assertEqual(self.page.context["form"].initial[AT], "Museum of Nowhere")


class VialPageTests(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        self.ann = person("ann", SAMPLES_PRIVATE)
        self.client.force_login(self.ann)
        storage.add(BOXES, self.ann)

    def kept_at(self, number):
        page = self.client.get(reverse("samples_vial", args=[number])).content.decode()
        found = re.search(r'<dt class="card-label">Kept at</dt><dd[^>]*>(.*?)</dd>', page, re.S)
        return found and (unescape(words(found[1])), re.findall(r'href="([^"]*)"', found[1]))

    def test_each_step_leads_to_what_else_is_there(self):
        for number, text in ((5, ""), (6, "Lab"), (7, "Museum of Nowhere"), (8, "Somewhere <b>, 2015"), (950, "")):
            make_sample(vial=number, **{AT: text})
        there = Places()
        pages = [reverse("samples_storage_place", args=[there.called(way).pk]) for way in ("Lab", "Lab > Freezer 1", "Lab > Freezer 1 > Box 1")]
        for number, found in ((5, ("Lab > Freezer 1 > Box 1", pages)), (6, ("Lab > Freezer 1 > Box 1", pages)), (8, ("Somewhere <b>, 2015", [])), (950, None)):
            with self.subTest(number=number):
                self.assertEqual(self.kept_at(number), found)
        self.assertEqual(self.kept_at(7)[0], "Museum of Nowhere")

    def test_who_sees_only_public_samples_sees_only_what_the_vial_says(self):
        make_sample(vial=5)
        make_sample(vial=6, **{AT: "Lab > Freezer 2"})
        self.client.force_login(person("reader", SAMPLES_BROWSE))
        self.assertIsNone(self.kept_at(5))
        self.assertEqual(self.kept_at(6), ("Lab > Freezer 2", []))


class FilterTests(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        self.ann = person("ann", SAMPLES_PRIVATE)
        storage.add(BOXES, self.ann)
        for number, text in ((5, ""), (150, ""), (7, "Museum of Nowhere"), (950, "")):
            make_sample(vial=number, **{AT: text})

    def found(self, text):
        page = self.client.get(reverse("samples"), {"storage": text})
        self.assertEqual(page.status_code, 200)
        return page, sorted(line["sample"].vial.number for line in page.context.get("lines") or ())

    def test_what_is_at_a_place(self):
        self.client.force_login(self.ann)
        for text, numbers in (("Lab", [5, 150]), ("box 2", [150]), ("Museum of Nowhere", [7]), ("No place yet", [950]), ("Mars", [])):
            with self.subTest(text=text):
                self.assertEqual(self.found(text)[1], numbers)
        self.assertContains(self.found("box 2")[0], "Kept at: box 2")
        self.assertContains(self.found("")[0], '<option value="Lab &gt; Freezer 1 &gt; Box 2"></option>')

    def test_not_for_who_sees_only_public_samples(self):
        """Else the number of a vial would say what the list of places has, and that is not public."""
        self.client.force_login(person("reader", SAMPLES_BROWSE))
        page, numbers = self.found("box 2")
        self.assertEqual(numbers, [5, 7, 150, 950])
        self.assertNotContains(page, "Kept at")
        self.assertNotContains(page, "Freezer 1")


class ExcelTests(TableCase):
    def setUp(self):
        storage.add(BOXES, self.by)

    def test_where_each_one_is(self):
        samples = {number: make_sample(vial=number, **{AT: text}) for number, text in ((5, ""), (6, "Lab"), (7, "Somewhere, 2015"), (950, ""))}
        found = {}
        self.downloaded(lambda cells: found.update({key: cell.value for key, cell in cells.items()}))
        self.assertEqual({number: (found[sample.pk, AT], found[sample.pk, "storagePlace"]) for number, sample in samples.items()}, {
            5: (None, "Lab > Freezer 1 > Box 1"), 6: ("Lab", "Lab > Freezer 1 > Box 1"), 7: ("Somewhere, 2015", "Somewhere, 2015"), 950: (None, None)})

    def test_it_is_only_there_to_read(self):
        sample = make_sample(vial=5)
        self.assertEqual(self.check(self.downloaded()).report["changes"]["first"], [])
        load = self.check(self.downloaded(lambda cells: setattr(cells[sample.pk, "storagePlace"], "value", "Museum of Nowhere")))
        self.assertEqual((load.report["changes"]["first"], "storagePlace" in str(load.report)), ([], True))

    def test_new_places_come_with_a_table_and_go_with_undo(self):
        one, two = make_sample(vial=5), make_sample(vial=6)
        load = self.save("vialNumber,storageLocation\n5,Freezer 2 > Box 8\n6,museum of nowhere\n")
        self.assertEqual([self.said(one).vial.storageLocation, self.said(two).vial.storageLocation], ["Lab > Freezer 2 > Box 8", "Museum of Nowhere"])
        new = Places().called("Lab > Freezer 2 > Box 8")
        self.assertEqual(load.report["places"], [new.pk])
        self.assertEqual(Update.objects.get(table=Update.STORAGE, number=new.pk).why, "Table: samples.csv")
        self.assertIn("This place is new, and goes on the list.", [why for _, _, why in self.remarks(load, "look_at")])
        undoing.undo(load.pk, self.by)
        self.assertEqual((ways(), {one.vial.storageLocation for one in Sample.objects.select_related("vial")}), (
            ["Lab", "Lab > Freezer 1", "Lab > Freezer 1 > Box 1", "Lab > Freezer 1 > Box 2", "Lab > Freezer 2", "Lab > Freezer 2 > Box 1", "Museum of Nowhere"], {""}))

    def test_a_new_place_stays_when_somebody_uses_it_since(self):
        make_sample(vial=5)
        load = self.save("vialNumber,storageLocation\n5,Annex > Cabinet\n")
        make_sample(vial=6, **{AT: "Annex"})
        undoing.undo(load.pk, self.by)
        self.assertEqual(ways()[0:2], ["Annex", "Lab"])

    def test_a_name_that_two_boxes_have(self):
        make_sample(vial=5)
        load = self.check("vialNumber,storageLocation\n5,Box 1\n")
        self.assertEqual(load.state, load.State.FAILED)
        [(column, text, why)] = self.remarks(load, "errors")
        self.assertEqual((text, why), ("Box 1", "There are 2 places with this name."))

    def test_many_rows_take_as_many_questions_as_a_few(self):
        for number in range(1, 31):
            make_sample(vial=number)
        asked = {}
        for text in ("Freezer 2 > Box 1", "Freezer 2 > Rack {}"):
            for count in (3, 30):
                rows = [f"{number},{text.format(number)}" for number in range(1, count + 1)]
                load = self.receive("samples.csv", "\n".join(["vialNumber,storageLocation", *rows]).encode(), self.by)
                with CaptureQueriesContext(connection) as queries:
                    loading.check(load.pk)
                asked[text, count] = len(queries)
        self.assertEqual(asked["Freezer 2 > Box 1", 3], asked["Freezer 2 > Box 1", 30])
        self.assertLess(asked["Freezer 2 > Rack {}", 30] - asked["Freezer 2 > Rack {}", 3], 30)   # one for each new place


class NewSamplesTests(AddCase):
    def test_a_table_with_new_samples(self):
        storage.add(BOXES, self.by)
        load = self.save(self.table(f"5,{MINOR},1,,Norway,,,,Freezer 2 > Box 8", f",{MINOR},1,,Norway,,,,", headings=f"{HEADINGS},storageLocation"))
        self.assertEqual([one.vial.storageLocation for one in self.new(load)], ["Lab > Freezer 2 > Box 8", ""])
        self.assertIn("Lab > Freezer 2 > Box 8", ways())
        self.assertEqual(len(load.report["places"]), 1)
        undoing.undo(load.pk, self.by)
        self.assertNotIn("Lab > Freezer 2 > Box 8", ways())
        self.assertEqual(Update.objects.filter(table=Update.STORAGE, kind="gone").get().why, "Undone: samples.csv")


class AccountTests(EditPageCase):
    def test_the_name_stays_when_the_account_goes(self):
        who = person("leaves", SAMPLES_EDIT)
        storage.add({"Annex": ()}, who)
        who.delete()
        update = Update.objects.get(table=Update.STORAGE)
        self.assertEqual((update.by, update.by_name), (None, "leaves"))
