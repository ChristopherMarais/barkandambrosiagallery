"""The pages for the places where samples are kept, and the forms to update them (storage_views.py, storage_forms.py)."""
import re
from unittest import mock

from django.contrib.messages import get_messages
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from beetlesgallery.beetles_app.areas import SAMPLES_BROWSE, SAMPLES_EDIT, SAMPLES_NAMES, SAMPLES_PRIVATE
from beetlesgallery.beetles_app.testing import PageBehaviourCase

from . import storage
from .locking import BUSY, Busy
from .models import StoragePlace, Update, Vial
from .storage import NUMBERS, Places
from .test_light_pages import tips, words
from .testing import Form, make_sample, person

ADD, EDIT, PLACE, REMOVE, MANY = (f"samples_storage_{name}" for name in ("add", "edit", "place", "remove", "add_many"))


class StorageCase(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        self.ann = person("ann", SAMPLES_EDIT)
        self.client.force_login(self.ann)
        storage.add({"Lab > Freezer 1 > Box 1": [[1, 100]], "Lab > Freezer 1 > Box 2": [[101, 200]], "Lab > Freezer 2": (), "Museum of Nowhere": ()}, self.ann)

    def at(self, way):
        found = Places().called(way)
        self.assertIsNotNone(found, way)
        return found

    def ways(self):
        return [place.way for place in Places().all.values()]

    def open(self, name, way=None, asked=""):
        self.page = self.client.get(reverse(name, args=[self.at(way).pk] if way else []) + asked)
        self.assertEqual(self.page.status_code, 200)
        return self.page

    def send(self, **typed):
        asked = self.page.request["PATH_INFO"] + (f"?{self.page.request['QUERY_STRING']}" if self.page.request.get("QUERY_STRING") else "")
        self.page = self.client.post(asked, Form(self.page, "sample-form").values | typed)

    def typed(self, field):
        return Form(self.page, "sample-form").values[field]

    def problems(self):
        """{a field: what the page says about it}, as people read it."""
        self.assertEqual(self.page.status_code, 200, "it was saved")
        self.assertContains(self.page, f"Not {self.page.context['form'].done} yet.")
        return {("" if name == "__all__" else name): " ".join(words(str(error)) for error in errors) for name, errors in self.page.context["form"].errors.items()}

    def assertSaved(self, said, page=None):
        self.assertEqual(self.page.status_code, 302, self.page.context and self.page.context["form"].errors)
        self.assertEqual([str(message) for message in get_messages(self.page.wsgi_request)], [said])
        if page:
            self.assertEqual(self.page["Location"], page)
        self.page = self.client.get(self.page["Location"])   # there they read it
        self.assertEqual(self.page.status_code, 200)

    def rows(self):
        """[(a place in the list, what there is to say about it, how many samples)]"""
        html = self.page.content.decode()
        its = re.search(r'<ul[^>]*data-testid="places">(.*?)</ul>', html, re.S)
        return [tuple(words(part) for part in re.findall(r"<span class=\"(?:block|shrink-0)[^>]*>(.*?)</span>", row, re.S))
                for row in re.findall(r"<li>(.*?)</li>", its[1], re.S)] if its else []

    def part(self, testid):
        html = self.page.content.decode()
        found = re.search(rf'<(\w+)[^>]*data-testid="{testid}"[^>]*>(.*?)</\1>', html, re.S)
        return words(found[2]) if found else None


class WhoTests(StorageCase):
    def test_who_sees_it(self):
        pages = [reverse("samples_storage"), reverse(PLACE, args=[self.at("Lab").pk])]
        for switches, status in (((SAMPLES_BROWSE,), 403), ((SAMPLES_NAMES,), 403), ((SAMPLES_PRIVATE,), 200), ((SAMPLES_EDIT,), 200)):
            self.client.force_login(person(f"with {switches[0]}", *switches))
            for page in pages:
                with self.subTest(switches=switches, page=page):
                    self.assertEqual(self.client.get(page).status_code, status)

    def test_who_can_update_it(self):
        self.client.force_login(person("reader", SAMPLES_PRIVATE))
        make_sample(vial=7, storageLocation="Somewhere, 2015")
        its = self.at("Lab > Freezer 1 > Box 1").pk
        for name, args in ((ADD, []), (MANY, []), (EDIT, [its]), (REMOVE, [its]), ("samples_storage_written", [])):
            with self.subTest(name=name):
                self.client.post(reverse(name, args=args), {"name": "x", "places": "x", "all": "1"})
        self.assertEqual(self.ways(), ["Lab", "Lab > Freezer 1", "Lab > Freezer 1 > Box 1", "Lab > Freezer 1 > Box 2", "Lab > Freezer 2", "Museum of Nowhere"])
        for page in (self.open("samples_storage"), self.open(PLACE, "Lab > Freezer 1 > Box 1")):
            self.assertNotRegex(page.content.decode().split("<main", 1)[1], "/samples/storage/(add|[0-9]+/(edit|remove))/|<form method=\"post\" action=\"[^\"]*storage|>Add<")
            self.assertNotIn("Two names for one place", tips(page))

    def test_the_tab(self):
        for switch, there in ((SAMPLES_BROWSE, False), (SAMPLES_PRIVATE, True)):
            self.client.force_login(person(switch, switch))
            page = self.client.get(reverse("samples"))
            self.assertEqual(f'href="{reverse("samples_storage")}"' in page.content.decode(), there)


class ListTests(StorageCase):
    def test_what_is_there(self):
        for said in ({"vial": 5}, {"vial": 5}, {"vial": 150, "storageLocation": "Museum of Nowhere"}, {"vial": 999}, {}, {"vial": 8, "gone_since": "2026-12-01T00:00Z"}):
            make_sample(**said)
        self.open("samples_storage")
        self.assertEqual(self.rows(), [("Lab", "4 places in it", "2 samples"), ("Museum of Nowhere", "1 sample")])
        self.assertEqual(self.part("no-place"), "2 samples with no place yet")
        address = re.search(r'href="([^"]*)"[^>]*data-testid="no-place"', self.page.content.decode())[1]
        self.assertEqual(self.client.get(address).context["counts"]["samples"], 2)

    def test_when_nothing_is_there_yet(self):
        StoragePlace.objects.exclude(inside__inside=None).delete()
        StoragePlace.objects.exclude(inside=None).delete()
        StoragePlace.objects.all().delete()
        self.assertContains(self.open("samples_storage"), "No places yet.")
        self.assertIsNone(self.part("no-place"))

    def test_a_search(self):
        for asked, found in (("box", [("Lab > Freezer 1 > Box 1", "Vials 1 to 100", "Empty"), ("Lab > Freezer 1 > Box 2", "Vials 101 to 200", "Empty")]),
                             ("freezer 2", [("Lab > Freezer 2", "Empty"), ("Lab > Freezer 1 > Box 2", "Vials 101 to 200", "Empty")]), ("xyz", [])):
            with self.subTest(asked=asked):
                self.open("samples_storage", asked=f"?q={asked}")
                self.assertEqual(self.rows(), found)
                self.assertEqual("No place has these words." in self.page.content.decode(), not found)
                self.assertIsNone(self.part("updates"))

    def test_where_a_vial_belongs(self):
        make_sample(vial=5)
        make_sample(vial=6, storageLocation="Museum of Nowhere")
        make_sample(vial=7, storageLocation="Somewhere, 2015")
        make_sample(vial=950)
        make_sample(vial=8, gone_since="2026-12-01T00:00Z")
        for asked, said in (("8", "Vial 8: removed"), ("5", "Vial 5: Lab > Freezer 1 > Box 1"), ("vial 5", "Vial 5: Lab > Freezer 1 > Box 1"), ("%236", "Vial 6: Museum of Nowhere"),
                            ("7", "Vial 7: Somewhere, 2015"), ("950", "Vial 950: no place yet"), ("30", "There is no vial 30."), ("999999999", "There is no vial 999999999.")):
            with self.subTest(asked=asked):
                self.open("samples_storage", asked=f"?q={asked}")
                by_number = "By its number: Lab > Freezer 1 > Box 1" if asked in ("%236", "7", "8", "30") else None   # not where it is, but where it would be
                self.assertEqual((self.part("of-a-vial"), self.part("by-number"), self.rows()), (f"{said} {by_number or ''}".strip(), by_number, []))
        storage.add({"Cabinet 30": ()}, self.ann)
        self.open("samples_storage", asked="?q=30")
        self.assertEqual(self.rows(), [("Cabinet 30", "Empty")])

    def test_strange_searches(self):
        for asked in ("%00", "%3Cscript%3E", "'", "1234567890123", "9" * 400, "%F0%9F%AA%B2"):
            with self.subTest(asked=asked):
                self.assertNotContains(self.open("samples_storage", asked=f"?q={asked}"), "<script>\"")

    def test_what_is_not_on_the_list_yet(self):
        for vial, text in ((7, "Somewhere, 2015"), (8, "Somewhere, 2015"), (9, "Cabinet > Drawer"), (10, "x" * 120), (11, "museum of nowhere")):
            make_sample(vial=vial, storageLocation=text)
        written = reverse("samples_storage_written")
        self.open("samples_storage")
        self.assertEqual(re.findall(r'<button name="text" value="([^"]*)"', self.page.content.decode()), ["Somewhere, 2015", "Cabinet > Drawer".replace(">", "&gt;"), "x" * 120])
        self.page = self.client.post(written, {"text": "Somewhere, 2015"})
        self.assertSaved("Somewhere, 2015 is on the list now.")
        self.assertEqual(self.ways()[-1], "Somewhere, 2015")
        self.page = self.client.post(written, {"text": "nobody wrote this"})
        self.assertNotIn("nobody wrote this", self.ways())
        self.page = self.client.post(written, {"all": "1"})
        self.assertEqual([str(message) for message in get_messages(self.page.wsgi_request)][-2:], ["Cabinet > Drawer is on the list now.", "1 of these is too long for a name."])
        self.assertIn("Cabinet > Drawer", self.ways())
        self.assertEqual(self.client.get(written).status_code, 405)

    def test_all_of_them_at_once(self):
        for vial in range(7, 10):
            make_sample(vial=vial, storageLocation=f"Museum {vial}")
        self.assertContains(self.open("samples_storage"), 'data-testid="add-all"')
        self.page = self.client.post(reverse("samples_storage_written"), {"all": "1"})
        self.assertSaved("3 places are on the list now.")
        self.assertEqual(self.ways()[-4:], ["Museum 7", "Museum 8", "Museum 9", "Museum of Nowhere"])
        self.assertIsNone(self.part("written"))

    def test_while_a_copy_is_loaded(self):
        make_sample(vial=7, storageLocation="Somewhere, 2015")
        with mock.patch("beetlesgallery.lab.editing.saving", side_effect=Busy):
            self.page = self.client.post(reverse("samples_storage_written"), {"all": "1"})
        self.assertSaved(BUSY)

    def test_the_latest_updates_say_which_place_it_was(self):
        box = self.at("Lab > Freezer 1 > Box 2")
        storage.save(box.pk, self.ann, name=box.name, inside=box.inside_id, ranges=[[101, 150]], notes="")
        museum = self.at("Museum of Nowhere")
        storage.save(museum.pk, self.ann, name=museum.name, inside=None, ranges=[], notes="Ask for Jane")
        storage.remove(museum.pk, self.ann)
        self.open("samples_storage")
        its = [words(line) for line in re.findall(r"<li class=\"py-2\">(.*?)</li>", self.page.content.decode(), re.S)]
        self.assertRegex(its[0], r"^\d+ \w+ 2\d{3} \d\d:\d\d, ann: Removed Place: Museum of Nowhere\s+empty Notes: Ask for Jane\s+empty$")
        self.assertRegex(its[1], "ann: Updated Museum of Nowhere Notes: empty Ask for Jane$")
        self.assertRegex(its[2], "ann: Updated Lab > Freezer 1 > Box 2 Vials: 101 to 200 101 to 150$")
        self.assertRegex(its[-1], "ann: Added Place: Lab$")


class PlacePageTests(StorageCase):
    def test_a_box(self):
        make_sample(vial=5, species="Fictus minor")
        make_sample(vial=5, species="Fictus major")
        make_sample(vial=6, storageLocation="Museum of Nowhere")
        make_sample(vial=7, storageLocation="Somewhere, 2015")
        make_sample(vial=950, storageLocation="Lab > Freezer 1 > Box 1")
        make_sample(vial=150)
        self.open(PLACE, "Lab > Freezer 1 > Box 1")
        self.assertEqual(self.part("steps"), "Storage › Lab › Freezer 1")
        self.assertEqual((self.part("numbers"), self.part("samples")), ("Vials 1 to 100", "3 samples"))
        html = self.page.content.decode()
        lines = [words(line) for line in re.findall(r'<li class="flex flex-wrap items-center gap-x-4 py-1">(.*?)</li>', html, re.S)]
        self.assertEqual(lines, ["Vial 5 Fictus minor, Fictus major", "Vial 950 Not identified", "Vial 6 Museum of Nowhere", "Vial 7 Somewhere, 2015"])
        self.assertEqual(self.part("missing"), "No vials yet with these numbers: 1 to 4 and 8 to 100")
        address = re.search(r'href="([^"]*)"[^>]*data-testid="samples"', html)[1]
        self.assertEqual(self.client.get(address.replace("&amp;", "&")).context["counts"], {"samples": 3, "vials": 2})

    def test_a_freezer(self):
        make_sample(vial=5)
        make_sample(vial=950, storageLocation="Lab > Freezer 1")
        make_sample(storageLocation="Lab > Freezer 1", species="Fictus minor")
        self.open(PLACE, "Lab > Freezer 1")
        self.assertEqual(self.rows(), [("Box 1", "Vials 1 to 100", "1 sample"), ("Box 2", "Vials 101 to 200", "Empty")])
        self.assertEqual(self.part("samples"), "3 samples")
        self.assertContains(self.page, "In none of these")
        self.assertEqual([words(line) for line in re.findall(r'<li class="flex flex-wrap items-center gap-x-4 py-1">(.*?)</li>', self.page.content.decode(), re.S)],
                         ["Vial 950 Not identified", f"Record {Vial.objects.get(number=None).samples.get().pk} Fictus minor"])

    def test_a_new_box(self):
        self.open(PLACE, "Lab > Freezer 1 > Box 1")
        self.assertContains(self.page, "No samples here.")
        self.assertIsNone(self.part("missing"))

    def test_a_box_with_vials_from_all_over(self):
        """The database gets no more questions about it than about one with vials in a row."""
        storage.add({"Box A": [[500, 520]], "Box B": [[number, number] for number in range(601, 700, 2)]}, self.ann)
        for number in (510, 601, 605):
            make_sample(vial=number)
        self.open(PLACE, "Box A")
        asked = []
        for way in ("Box A", "Box B"):
            with CaptureQueriesContext(connection) as queries:
                self.open(PLACE, way)
            asked.append(len(queries))
        self.assertEqual(*asked)
        self.assertContains(self.page, "603, 607, 609, 611, 613, 615, 617, 619, 621, 623 and others")   # not in use

    def test_more_than_fits(self):
        for vial in range(1, 8):
            make_sample(vial=vial)
        with mock.patch("beetlesgallery.lab.storage_views.VIALS", 5):
            self.open(PLACE, "Lab > Freezer 1 > Box 1")
        html = self.page.content.decode()
        self.assertEqual(len(re.findall(r'<li class="flex flex-wrap items-center gap-x-4 py-1">', html)), 5)
        self.assertContains(self.page, "All 7 samples")

    def test_removed_samples_are_not_here(self):
        make_sample(vial=5, gone_since="2026-12-01T00:00Z")
        self.open(PLACE, "Lab > Freezer 1 > Box 1")
        self.assertContains(self.page, "No samples here.")

    def test_one_that_is_not_there(self):
        for name in (PLACE, EDIT, REMOVE):
            self.page = self.client.get(reverse(name, args=[987654]))
            self.assertSaved("That place is not on the list any more.", reverse("samples_storage"))

    def test_nothing_that_somebody_typed_becomes_part_of_a_page(self):
        bad = "\"'</title><script>alert(1)</script>".replace(">", "")
        bad_notes = "</p><script>alert(2)</script>"
        StoragePlace.objects.create(name=bad, notes=bad_notes)
        make_sample(vial=7, storageLocation="<script>alert(3)</script> <b>")
        way = self.ways()[0]
        for page in (self.open("samples_storage"), self.open("samples_storage", asked="?q=script"), self.open(PLACE, way), self.open(EDIT, way), self.open(REMOVE, way)):
            self.assertNotRegex(page.content.decode(), r"<script(>| )alert|</title><script|<b>$")


class EditTests(StorageCase):
    def test_nothing(self):
        self.open(EDIT, "Lab > Freezer 1 > Box 1")
        self.assertEqual([self.typed(name) for name in ("name", "inside", "numbers", "notes")], ["Box 1", "Lab > Freezer 1", "1 to 100", ""])
        before = Update.objects.count()
        self.send()
        self.assertSaved("There was nothing to save.", reverse(PLACE, args=[self.at("Lab > Freezer 1 > Box 1").pk]))
        self.assertEqual(Update.objects.count(), before)

    def test_all_of_it(self):
        make_sample(vial=950, storageLocation="Lab > Freezer 1 > Box 1")
        box = self.at("Lab > Freezer 1 > Box 1")
        self.open(EDIT, box.way)
        self.send(name="Box A", inside="freezer 2", numbers="vials 1-50, 300", notes="Ask first\nThen look")
        self.assertSaved("Saved. 1 vial says the new name.", reverse(PLACE, args=[box.pk]))
        now = self.at("Lab > Freezer 2 > Box A")
        self.assertEqual((now.pk, now.ranges, now.notes), (box.pk, [[1, 50], [300, 300]], "Ask first\nThen look"))
        self.assertEqual(Vial.objects.get(number=950).storageLocation, "Lab > Freezer 2 > Box A")
        self.assertEqual(self.part("notes"), "Ask first Then look")
        self.open(EDIT, now.way)
        self.send(inside="", numbers="", notes="")
        self.assertSaved("Saved. 1 vial says the new name.")
        self.assertEqual((self.at("Box A").ranges, self.at("Box A").notes), ([], ""))

    def test_what_cannot_be(self):
        for typed, said in (
                ({"name": ""}, {"name": "Write the name."}), ({"name": "Lab > Box"}, {"name": "Write only its own name here. What it is in goes in the next box."}),
                ({"name": "x" * 101}, {"name": "That is too long for a name."}), ({"inside": "Lab > Freezer 1 > Box 1"}, {"inside": "A place cannot be in itself."}),
                ({"inside": "Lab > Freezer 1 > Box 1 > Corner"}, {"inside": "A place cannot be in itself."}),
                ({"numbers": "some"}, {"numbers": "Write “some” like 1201 to 1300, or 1350."}), ({"numbers": "9 to 3"}, {"numbers": "In “9 to 3” the last number is lower than the first."})):
            with self.subTest(typed=typed):
                self.open(EDIT, "Lab > Freezer 1 > Box 1")
                self.send(**typed)
                self.assertEqual(self.problems(), said)
                self.send()   # again is no answer to these
                self.assertEqual(self.problems(), said)

    def test_what_gets_too_long(self):
        """Every vial in it says the whole way, and that has to fit in its form."""
        storage.keep([" > ".join(["Lab", "Freezer 2", *["x" * 95] * 4, "y" * 83])], self.ann)   # 493 letters
        for typed, problem in (({"name": "Laboratory1"}, {"name": "That is too long: with all that it is in, it can have 500 letters."}),
                               ({"name": "L" * 101}, {"name": "That is too long for a name."})):
            with self.subTest(typed=typed):
                self.open(EDIT, "Lab")
                self.send(**typed)
                self.assertEqual(self.problems(), problem)
        self.open(EDIT, "Lab")
        self.send(name="Laboratory")
        self.assertSaved("Saved.")
        self.assertEqual(max(map(len, self.ways())), 500)

    def test_a_name_that_two_places_have(self):
        storage.add({"Lab > Freezer 2 > Box 1": ()}, self.ann)
        self.open(EDIT, "Museum of Nowhere")
        self.send(inside="box 1")
        self.assertEqual(self.problems(), {"inside": "There are 2 places with this name."})
        self.assertEqual(Form(self.page, "sample-form").offers["inside"], ["Lab > Freezer 1 > Box 1", "Lab > Freezer 2 > Box 1"])

    def test_numbers_of_another_place(self):
        self.open(EDIT, "Lab > Freezer 1 > Box 2")
        self.send(numbers="91 to 200")
        self.assertEqual(self.problems(), {"numbers": "In another place now: 91 to 100 in Lab > Freezer 1 > Box 1. They will be here from now on."})
        self.send()
        self.assertSaved("Saved.")
        self.assertEqual((self.at("Lab > Freezer 1 > Box 1").ranges, self.at("Lab > Freezer 1 > Box 2").ranges), ([[1, 90]], [[91, 200]]))

    def test_very_many_vials(self):
        self.open(EDIT, "Museum of Nowhere")
        self.send(numbers="1000 to 20000")
        self.assertEqual(self.problems(), {"numbers": "That is 19 001 vials."})
        self.send(numbers="1000 to 2000")   # another question
        self.assertEqual(self.problems(), {"numbers": "That is 1 001 vials."})
        self.send()
        self.assertSaved("Saved.")

    def test_nearly_the_same_name_as_another_one(self):
        self.open(EDIT, "Lab > Freezer 2")
        self.send(inside="", name="Museum of Nowhre")
        self.assertEqual(self.problems(), {"name": "Museum of Nowhere has nearly the same name."})
        self.send()
        self.assertSaved("Saved.")
        self.open(EDIT, "Lab > Freezer 1 > Box 2")
        self.send(name="Box 3")
        self.assertSaved("Saved.")

    def test_two_names_of_one_place_become_one(self):
        storage.add({"MoN": [[500, 510]]}, self.ann, notes="Ask for Jane")
        make_sample(vial=950, storageLocation="MoN")
        self.open(EDIT, "MoN")
        self.send(name="museum of nowhere", numbers="500 to 520")
        self.assertEqual(self.problems(), {"name": "Museum of Nowhere is there already. The two become one place."})
        self.send()
        museum = self.at("Museum of Nowhere")
        self.assertSaved("MoN and Museum of Nowhere are one place now. 1 vial says the new name.", reverse(PLACE, args=[museum.pk]))
        self.assertEqual((museum.ranges, museum.notes), ([[500, 520]], "Ask for Jane"))
        self.assertNotIn("MoN", self.ways())
        self.assertEqual(Vial.objects.get(number=950).storageLocation, "Museum of Nowhere")

    def test_only_an_empty_place_becomes_another_one(self):
        self.open(EDIT, "Lab > Freezer 1")
        self.send(name="Freezer 2")
        self.assertEqual(self.problems(), {"name": "Lab > Freezer 2 is there already. Only a place with nothing in it can become one with it."})
        self.send(name="Freezer 1", inside="")   # and the other way round that is fine
        self.assertSaved("Saved.")

    def test_in_a_place_that_is_new(self):
        self.open(EDIT, "Lab > Freezer 1 > Box 2")
        self.send(inside="Lab > Frezer 2")
        self.assertEqual(self.problems(), {"inside": "This place is new, and goes on the list."})
        self.assertEqual(Form(self.page, "sample-form").offers["inside"], ["Lab > Freezer 2"])
        self.send()
        self.assertSaved("Saved.")
        self.assertIn("Lab > Frezer 2 > Box 2", self.ways())

    def test_somebody_else_was_first(self):
        box = self.at("Lab > Freezer 1 > Box 1")
        self.open(EDIT, box.way)
        storage.save(box.pk, self.ann, name="Box one", inside=box.inside_id, ranges=[[1, 90]], notes="")
        self.send(name="Box 1a", notes="Blue")
        self.assertEqual(self.problems(), {"name": "This was changed to “Box one” in the meantime."})
        self.send()
        self.assertSaved("Saved.")
        now = self.at("Lab > Freezer 1 > Box 1a")
        self.assertEqual((now.ranges, now.notes), ([[1, 90]], "Blue"))   # what this one did not touch stays as the other one left it

    def test_somebody_else_removed_it(self):
        self.open(EDIT, "Museum of Nowhere")
        storage.remove(self.at("Museum of Nowhere").pk, self.ann)
        self.send(name="Museum")
        self.assertSaved("That place is not on the list any more.", reverse("samples_storage"))

    def test_while_a_copy_is_loaded(self):
        self.open(EDIT, "Museum of Nowhere")
        with mock.patch("beetlesgallery.lab.editing.saving", side_effect=Busy):
            self.send(name="Museum")
        self.assertEqual((self.problems(), self.typed("name")), ({"": BUSY}, "Museum"))
        self.send()
        self.assertSaved("Saved.")


class AddTests(StorageCase):
    def test_a_box_in_a_freezer(self):
        self.open(PLACE, "Lab > Freezer 2")
        self.assertContains(self.page, f'href="{reverse(ADD)}?in={self.at("Lab > Freezer 2").pk}"')
        self.open(ADD, asked=f"?in={self.at('Lab > Freezer 2').pk}")
        self.assertEqual([self.typed(name) for name in ("name", "inside", "numbers", "notes")], ["", "Lab > Freezer 2", "", ""])
        self.send()
        self.assertEqual(self.problems(), {"name": "Write the name."})
        self.send(name="Box 7", numbers="300 to 399", notes="Blue lid")
        self.assertSaved("Lab > Freezer 2 > Box 7 is on the list.", reverse(PLACE, args=[self.at("Lab > Freezer 2 > Box 7").pk]))
        self.assertEqual((self.at("Lab > Freezer 2 > Box 7").ranges, self.part("notes")), ([[300, 399]], "Blue lid"))

    def test_one_after_the_other(self):
        self.open(ADD, asked=f"?after={self.at('Lab > Freezer 1 > Box 2').pk}")
        self.assertEqual([self.typed(name) for name in ("name", "inside", "numbers")], ["Box 3", "Lab > Freezer 1", "201 to 300"])
        self.send(then="more")
        self.assertSaved("Lab > Freezer 1 > Box 3 is on the list.", f"{reverse(ADD)}?after={self.at('Lab > Freezer 1 > Box 3').pk}")
        self.assertEqual([self.typed(name) for name in ("name", "inside", "numbers")], ["Box 4", "Lab > Freezer 1", "301 to 400"])
        self.send(numbers="301 to 350", then="")
        self.assertSaved("Lab > Freezer 1 > Box 4 is on the list.", reverse(PLACE, args=[self.at("Lab > Freezer 1 > Box 4").pk]))
        self.assertContains(self.page, "Add Box 5")

    def test_what_the_page_filled_in_is_looked_at_too(self):
        self.open(ADD, asked=f"?after={self.at('Lab > Freezer 1 > Box 2').pk}")
        storage.add({"Lab > Freezer 1 > Box 3": (), "Lab > Freezer 2 > Box 9": [[250, 260]]}, self.ann)   # somebody else in the meantime
        self.send()
        self.assertEqual(self.problems(), {"name": "Lab > Freezer 1 > Box 3 is there already.",
                                           "numbers": "In another place now: 250 to 260 in Lab > Freezer 2 > Box 9. They will be here from now on."})

    def test_one_that_is_there_or_nearly(self):
        self.open(ADD)
        self.send(name="museum of NOWHERE")
        self.assertEqual(self.problems(), {"name": "Museum of Nowhere is there already."})
        self.send(name="Museum of Nowere")
        self.assertEqual(self.problems(), {"name": "Museum of Nowhere has nearly the same name."})
        self.send()
        self.assertSaved("Museum of Nowere is on the list.")

    def test_a_column_from_excel(self):
        self.open(ADD)
        self.assertRegex(self.page.content.decode(), r'<textarea name="numbers"[^>]* rows="1"')   # a box for one line would lose the line breaks
        self.send(name="Box A", inside="Freezr 2", numbers="500\r\n502\r\n504\r\n")
        self.assertEqual([*self.problems()], ["inside"])
        self.assertRegex(self.page.content.decode(), r'<textarea name="numbers"[^>]* rows="4"')
        self.send(inside="Freezer 2")
        self.assertSaved("Lab > Freezer 2 > Box A is on the list.")
        self.assertEqual(self.at("Lab > Freezer 2 > Box A").ranges, [[500, 500], [502, 502], [504, 504]])

    def test_with_all_that_it_is_in(self):
        self.open(ADD)
        self.send(name="Drawer 3", inside="Annex > Cabinet")
        self.assertEqual(self.problems(), {"inside": "This place is new, and goes on the list."})
        self.send()
        self.assertSaved("Annex > Cabinet > Drawer 3 is on the list.")
        self.assertEqual(self.ways()[:3], ["Annex", "Annex > Cabinet", "Annex > Cabinet > Drawer 3"])

    def test_an_address_with_a_place_that_is_gone(self):
        for asked in ("?in=987654", "?after=987654", "?in=x", "?after=", "?in=" + "9" * 30):
            with self.subTest(asked=asked):
                self.open(ADD, asked=asked)
                self.assertEqual(self.typed("inside"), "")
                self.assertContains(self.page, f'<a href="{reverse("samples_storage")}" class="btn-secondary h-11">Cancel</a>')
                self.open(MANY, asked=asked)


class RemoveTests(StorageCase):
    def test_a_freezer_with_all_that_is_in_it(self):
        make_sample(vial=5)
        make_sample(vial=950, storageLocation="Lab > Freezer 1 > Box 2")
        self.open(REMOVE, "Lab > Freezer 1")
        self.assertContains(self.page, "The samples stay. The 2 places in it go too. Vials 1 to 200 have no place by number then. "
                                       "1 vial says this place by name. That stays too, and is under “Not on the list yet” then.")
        self.send()
        self.assertSaved("Lab > Freezer 1 is removed.", reverse(PLACE, args=[self.at("Lab").pk]))
        self.assertEqual(self.ways(), ["Lab", "Lab > Freezer 2", "Museum of Nowhere"])
        self.assertEqual(Vial.objects.get(number=950).storageLocation, "Lab > Freezer 1 > Box 2")

    def test_one_by_itself(self):
        self.open(REMOVE, "Museum of Nowhere")
        self.assertRegex(words(self.page.content.decode()), "Remove Museum of Nowhere .*The samples stay. (Remove|The site)")
        self.send()
        self.assertSaved("Museum of Nowhere is removed.", reverse("samples_storage"))


class ManyTests(StorageCase):
    def add(self, lines, inside="", **typed):
        self.open(MANY)
        self.send(places="\r\n".join(lines) if isinstance(lines, list) else lines, inside=inside, **typed)   # the way a browser sends them

    def numbers(self, start):
        return {place.way.removeprefix(start): place.ranges for place in Places().all.values() if place.way.startswith(start)}

    def test_lines_that_somebody_writes(self):
        self.add(["Box 3: 201 to 300", "", "Box 4: 301-400, 450", "box 5", "  Shelf > Box 6 : 500 "], inside="freezer 2")
        self.assertEqual(self.problems(), {"places": "This adds 4 places for 202 vials: Lab > Freezer 2 > Box 3: 201 to 300 Lab > Freezer 2 > Box 4: 301 to 400 and 450 "
                                                     "Lab > Freezer 2 > box 5 Lab > Freezer 2 > Shelf > Box 6: 500"})
        self.assertEqual(self.numbers("Lab > Freezer 2 > "), {})
        self.assertRegex(self.page.content.decode(), r'<textarea name="places"[^>]* rows="12"')   # as large as it was
        self.send()
        self.assertSaved("5 places are new on the list.", reverse(PLACE, args=[self.at("Lab > Freezer 2").pk]))
        self.assertEqual(self.numbers("Lab > Freezer 2 > "), {"Box 3": [[201, 300]], "Box 4": [[301, 400], [450, 450]], "box 5": [], "Shelf": [], "Shelf > Box 6": [[500, 500]]})

    def test_cells_from_excel(self):
        for at, (line, way, ranges) in enumerate((
                ("Annex\tBox 3\t201\t300", "Annex > Box 3", [[201, 300]]), ("Annex\tBox 4\t301 to 400", "Annex > Box 4", [[301, 400]]),
                ("Annex\t13\t401\t500", "Annex > 13", [[401, 500]]), ("Annex\t14\t501 to 600", "Annex > 14", [[501, 600]]), ("Annex\tBox 5\t\t", "Annex > Box 5", []),
                ("\tAnnex\tBox 6\t601\t", "Annex > Box 6", [[601, 601]]), ("Annex\tBox 7: 701 to 800", "Annex > Box 7", [[701, 800]]),
                ("Annex > Box 8\tVials 801-900", "Annex > Box 8", [[801, 900]]), ("Annex\tBox 9\t901–950, 960 and 970", "Annex > Box 9", [[901, 950], [960, 960], [970, 970]]),
                ("Annex\t2 left", "Annex > 2 left", []), ("Annex\tVial rack", "Annex > Vial rack", []))):
            with self.subTest(line=line):
                self.add(line)
                self.send()
                self.assertSaved(f"{'1 place is' if at else '2 places are'} new on the list.")
                self.assertEqual(self.at(way).ranges, ranges)

    def test_many_of_a_kind(self):
        self.add(["Box 1 to 200: 1001 to 21000", "Drawer 08 to 11", "Tray A1 to A3: 21001 to 21003", "Case to 7", "Case 1 to Shelf 3", "Row 2 Rack 1 to row 2 Rack 2"], inside="Annex")
        self.assertRegex(self.problems()["places"], r"This adds 211 places for 20 003 vials: Annex > Box 1: 1001 to 1100 Annex > Box 2: 1101 to 1200 Annex > Box 3: 1201 to 1300 … Annex > Row 2 Rack 2")
        self.send()
        self.assertSaved("212 places are new on the list.", reverse(PLACE, args=[self.at("Annex").pk]))
        its = self.numbers("Annex > ")
        self.assertEqual((its["Box 200"], its["Tray A3"]), ([[20901, 21000]], [[21003, 21003]]))
        self.assertEqual([name for name in its if name.startswith("Drawer")], ["Drawer 08", "Drawer 09", "Drawer 10", "Drawer 11"])
        self.assertEqual([name for name in its if name.startswith("Case")], ["Case 1 to Shelf 3", "Case to 7"])   # no rows: what they are called

    def test_boxes_with_vials_from_all_over(self):
        """All that it says about them is short, also when a box has a hundred numbers."""
        odd, even = (", ".join(map(str, range(start, 400, 2))) for start in (301, 302))
        self.add([f"Box 3: {odd}", f"Box 4\t{even}"])
        said = self.problems()["places"]
        self.assertEqual(said, "This adds 2 places for 99 vials: Box 3: 301, 303, 305, 307, 309, 311, 313, 315, 317, 319 and others "
                               "Box 4: 302, 304, 306, 308, 310, 312, 314, 316, 318, 320 and others")
        self.send()
        self.assertSaved("2 places are new on the list.", reverse("samples_storage"))
        self.assertEqual((self.at("Box 3").ranges[-1], len(self.at("Box 4").ranges)), ([399, 399], 49))
        self.add(f"Box 5: {odd}")
        self.assertEqual(self.problems(), {"places": "Line 1: 301, 303, 305, 307, 309, 311, 313, 315, 317, 319 and others are in Box 3 already."})

    def test_odd_long_texts_are_read_at_once(self):
        """Patterns that look for these things would take years for some of them."""
        for odd in ("Annex\t1" + " to 1" * 20_000 + "x", "Annex\tBox " + "1" * 50_000 + " to 5", "-" * 200_000 + "x", "1 to " * 40_000 + "1", "a > " * 50_000 + "b", "a\t" * 50_000 + "b"):
            with self.subTest(odd=odd[:12]):
                self.add(odd)
                self.assertIn("too long", self.problems()["places"])
        self.add("\n".join(["Box 3: some"] * 1001))
        self.assertEqual(self.problems(), {"places": "That is more than 1 000 places at once."})

    def test_what_cannot_be_read(self):
        for lines, said in (
                ("Box 3: some", "Line 1: Write “some” like 1201 to 1300, or 1350."), (["", ": 1 to 5"], "Line 2: Write the name of the place before its vials."),
                ("Box 1 to 3: 1000 to 1100", "Line 1: 1000 to 1100 cannot be shared evenly by 3 places."), ("Box 5 to 3", "Line 1: In “Box 5 to 3” the last number is not higher than the first."),
                ("Box 1 to 5000", "Line 1: “Box 1 to 5000” makes 5 000 places."), ("x" * 101, "Line 1: That is too long for a name."),
                (" > ".join(["x" * 100] * 5), "Line 1: That is too long: with all that it is in, it can have 500 letters."),
                (["Box 7", "Box 8", "box  7"], "Line 3: box 7 is in line 1 too."), (["Box 7: 300 to 400", "Box 8: 400"], "Line 2: 400 is in another place here too."),
                ("Box 1: 300 to 400", "Line 1: Lab > Freezer 1 > Box 1 is there already, with 1 to 100."), ("Shelf: 5 to 7", "Line 1: 5 to 7 are in Lab > Freezer 1 > Box 1 already."),
                ("", "Write at least one place."), ("Lab > Freezer 1 > Box 1: 1 to 100", "All of these are on the list already."), (["Box 1", "Museum of Nowhere"], "All of these are on the list already."),
                (["Box 1 to 900", "Shelf 1 to 900"], "That is more than 1 000 places at once.")):
            with self.subTest(lines=lines):
                self.add(lines)
                self.assertEqual(self.problems(), {"places": said})
                self.send()   # again is no answer
                self.assertEqual(self.problems(), {"places": said})
        storage.add({"Lab > Freezer 2 > Box 1": ()}, self.ann)
        self.add("Box 1: 300 to 400")
        self.assertEqual(self.problems(), {"places": "Line 1: There are 2 places called “Box 1”. Write what it is in too."})
        self.assertEqual(len(self.ways()), 7)

    def test_not_all_mistakes_at_once(self):
        self.add([f"Box {number}: some" for number in range(1, 15)])
        said = self.problems()["places"]
        self.assertEqual((said.count("Line "), said[-22:]), (10, "And 4 more like these."))

    def test_numbers_for_a_place_that_has_none_yet(self):
        self.add(["Lab > Freezer 2: 700 to 800", "Box 1"])
        self.assertEqual(self.problems(), {"places": "This adds 1 place for 101 vials: Lab > Freezer 2: 700 to 800"})
        self.send()
        self.assertSaved("Saved.", reverse("samples_storage"))
        self.assertEqual(self.at("Lab > Freezer 2").ranges, [[700, 800]])
        self.assertEqual(Update.objects.filter(table=Update.STORAGE).latest("pk").values, {NUMBERS: ["", "700 to 800"]})
