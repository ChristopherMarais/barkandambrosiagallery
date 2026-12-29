"""Where places are: to fill in the rest of one, and to notice a state, a county or coordinates that cannot be right."""
from django.contrib.messages import get_messages
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from . import editing
from .models import Event
from .places import called, is_another
from .test_add_pages import ALL_OF_IT, MINOR, AddPageCase
from .test_browse import BrowseCase
from .test_edit_pages import VIAL, EditPageCase
from .testing import make_sample


class CalledTests(TestCase):
    def there(self, times=1, **event):
        for _ in range(times):
            make_sample(locality="Old Mill", **event)

    def test_the_rest_of_a_place(self):
        self.there(3, country="Norway", stateProvince="Viken", county="Lier", decimalLatitude=59.8, decimalLongitude=10.25)
        self.there(country="Norway", stateProvince="Viken", county="Lier", decimalLatitude=59.7, decimalLongitude=10.2)
        self.there(2, country="Norway")   # the same one, with less said about it
        self.there(country="Norway", stateProvince="Viken", county="Lier County")   # and here with a word more
        self.there(country="United States", stateProvince="Ohio")
        self.there()
        make_sample(locality="Old Mill road", country="Chile")
        lier = {"country": "Norway", "stateProvince": "Viken", "county": "Lier", "coordinates": "59.8, 10.25"}
        for text in ("Old Mill", "  old   MILL "):
            self.assertEqual(called(text), [lier, {"country": "United States", "stateProvince": "Ohio"}])
        self.assertEqual(called("Old Mill", most=1), [lier])
        make_sample(locality="Lone Mill")   # nothing else is known about it
        make_sample(country="Chile", stateProvince="Maule")   # nobody wrote down which place that was
        for text in ("", "Old", "New Mill", "Lone Mill"):
            self.assertEqual(called(text), [])

    def test_the_way_that_most_people_write_it(self):
        """Else the page fills in "PNG" by itself, and then asks about it."""
        self.there(country="PNG", stateProvince="Jiwaka Prov.", county="Mud")
        for _ in range(2):
            make_sample(locality="New Mill", country="Papua New Guinea", stateProvince="Jiwaka", county="Mud District")
        self.assertEqual(called("Old Mill"), [{"country": "Papua New Guinea", "stateProvince": "Jiwaka", "county": "Mud District"}])

    def test_only_a_few(self):
        for country in ("Norway", "Sweden", "Finland", "Denmark"):
            self.there(country=country)
        self.assertEqual([place["country"] for place in called("Old Mill")], ["Denmark", "Finland", "Norway"])


class StateAndCountyTests(EditPageCase):
    def there(self, times, **event):
        for _ in range(times):
            make_sample(**event)

    def test_a_state_in_another_country(self):
        self.there(2, country="United States", stateProvince="Florida")
        self.there(1, country="USA", stateProvince="Florida State")
        self.there(3, country="Freedonia", stateProvince="Central")
        self.there(1, country="Sylvania", stateProvince="Central")
        self.there(1, stateProvince="Florida")   # nobody wrote down the country
        sample = make_sample(vial=1)
        for country, state, *where in (("Mexico", "Florida", "United States"), ("Norway", "Central", "Freedonia", "Sylvania")):
            self.open(VIAL, sample)
            self.send(country=country, stateProvince=state)
            self.assertEqual((self.problems(), self.offers("country")), ({"country": f"So far {state} was always in {' or '.join(where)}."}, where))
        self.send()   # it is right: there is one there too
        self.assertSaved()
        self.open(VIAL, sample)
        self.send(county="Clay")   # nobody asks about what is there already
        self.assertSaved()
        for country, state in (("Sylvania", "Central"), ("United States", "Florida"), ("USA", "Florida"), ("Mexico", "Colima"), ("", "Florida")):
            self.open(VIAL, sample)
            self.send(country=country, stateProvince=state)
            self.assertNotIn("was always in", " ".join(self.problems().values()) if self.page.status_code == 200 else "", (country, state))

    def test_where_it_asks(self):
        """At what they did not change: that is most likely still about another place. When it can be the answer, the page offers what was there so far."""
        self.there(3, country="United States", stateProvince="Florida", county="Clay")
        self.there(3, country="Canada", stateProvince="Ontario")
        sample = make_sample(vial=1, country="United States", stateProvince="Florida", county="Clay")
        for typed, at, said, instead in (({"country": "Mexico"}, "stateProvince", "So far Florida was always in United States.", []),
                                         ({"stateProvince": "Colima"}, "county", "So far Clay was always in Florida.", []),
                                         ({"stateProvince": "Ontario", "county": ""}, "country", "So far Ontario was always in Canada.", ["Canada"])):
            with self.subTest(typed=typed):
                self.open(VIAL, sample)
                self.send(**typed)
                self.assertEqual((self.problems(), self.offers(at)), ({at: said}, instead))

    def test_not_after_two_times(self):
        """What this vial itself says now is no reason either."""
        self.there(1, country="Freedonia", stateProvince="Florida")
        sample = make_sample(vial=1, country="Freedonia", stateProvince="Florida")
        self.there(1, country="", stateProvince="Florida")
        self.open(VIAL, sample)
        self.send(country="United States")
        self.assertSaved()

    def test_a_county_in_another_state(self):
        self.there(3, country="United States", stateProvince="Florida", county="Clay County")
        sample = make_sample(vial=1, country="United States")
        self.open(VIAL, sample)
        self.send(stateProvince="Ohio", county="Clay County")
        self.assertEqual((self.problems(), self.offers("stateProvince")), ({"stateProvince": "So far Clay County was always in Florida."}, ["Florida"]))
        self.take("stateProvince", "Florida")
        self.send()
        self.assertSaved()

    def test_one_question_at_a_time(self):
        """For a state that is written another way, the page first asks about that."""
        self.there(3, country="United States", stateProvince="Florida")
        self.open(VIAL, make_sample(vial=1))
        self.send(country="Mexico", stateProvince="Floridaa")
        self.assertEqual((self.problems(), self.offers("stateProvince")), ({"stateProvince": "Others wrote it another way."}, ["Florida"]))
        self.take("stateProvince", "Florida")
        self.assertEqual(self.problems(), {"country": "So far Florida was always in United States."})
        self.send(country="Unted States")
        self.assertEqual([*self.problems()], ["country"])
        self.take("country", "United States")
        self.send()
        self.assertSaved()

    def test_one_mistake_is_one_question(self):
        """Not one more about what is in the country or the state that is written wrong, when it was there so far."""
        for state in ("Florida", "Ohio"):
            self.there(3, country="Norway", stateProvince=state, locality="Old Mill")
        sample = make_sample(vial=1, country="Norway", stateProvince="Ohio", locality="Old Mill")
        for typed, question in (({"stateProvince": "Colima"}, {"locality": "So far Old Mill was always in Florida or Ohio."}),
                                ({"stateProvince": "Floridaa"}, {"stateProvince": "Others wrote it another way."}),
                                ({"country": "Sweden"}, {"stateProvince": "So far Ohio was always in Norway.", "locality": "So far Old Mill was always in Norway."}),
                                ({"country": "Norwya"}, {"country": "We do not know this country."})):
            with self.subTest(typed=typed):
                self.open(VIAL, sample)
                self.send(**typed)
                self.assertEqual(self.problems(), question)
        self.send()   # and it can be right all the same
        self.assertEqual(self.page.status_code, 302)


class AnotherPlaceTests(AddPageCase):
    """Most new vials are made like the last one, and then something of the last place can stay behind."""
    def setUp(self):
        super().setUp()
        self.there = {"country": "Freedonia", "stateProvince": "North", "county": "Clay", "decimalLatitude": 10, "decimalLongitude": 20}
        self.last = make_sample(vial=1, species="Fictus minor", individualCount=1, locality="Old Mill", minimumElevationInMeters=0, verbatimCoordinates="N 10, E 20",
                                eventDate="2017", recordedBy="Doe, Jane", **self.there)

    def one_like_it(self, **typed):
        self.add_page(like=self.last)
        self.send(**MINOR, **typed)

    def test_a_place_that_was_always_somewhere_else(self):
        for number, place in enumerate(("New Mill", "New Mill", "new mill"), 2):
            make_sample(vial=number, locality=place, country="Freedonia", stateProvince="South", county="Mud", decimalLatitude=12, decimalLongitude=20)
        typed = {"locality": "new mill", "minimumElevationInMeters": "", "verbatimCoordinates": ""}
        self.one_like_it(**typed)
        self.assertEqual(self.problems(), {"stateProvince": "So far New Mill was always in South.", "county": "So far New Mill was always in Mud.",
                                           "coordinates": "This is still the same as for Old Mill."})
        self.assertEqual([self.offers(name) for name in ("stateProvince", "county", "coordinates")], [["South"], ["Mud"], []])
        self.take("stateProvince", "South")
        self.take("county", "Mud")
        self.assertEqual((self.problems(), self.offers("coordinates")), ({"coordinates": "This is still the same as for Old Mill."}, ["12.0, 20.0"]))
        self.take("coordinates", "12.0, 20.0")
        self.send()
        self.assertEqual(self.page.status_code, 302)
        event = Event.objects.latest("pk")
        self.assertEqual((event.locality, event.county, event.stateProvince, event.coordinates), ("New Mill", "Mud", "South", (12, 20)))

    def test_in_another_country(self):
        for number in (2, 3, 4):
            make_sample(vial=number, locality="New Mill", country="Norway")
        self.one_like_it(locality="New Mill")
        self.assertEqual((self.problems()["country"], self.offers("country")), ("So far New Mill was always in Norway.", ["Norway"]))
        Event.objects.filter(locality="New Mill").update(country="PNG")
        for number in range(5, 9):
            make_sample(vial=number, country="Papua New Guinea")
        self.one_like_it(locality="New Mill")
        self.assertEqual(self.offers("country"), ["Papua New Guinea"])   # the way that most people write it
        Event.objects.filter(vials__number=4).update(locality="")   # with two times nobody knows
        self.one_like_it(locality="New Mill")
        self.assertNotIn("country", self.problems())

    def test_what_is_only_right_for_the_last_place(self):
        """Zero metres is an elevation too."""
        Event.objects.update(maximumElevationInMeters=5, verbatimElevation="sea level")
        self.one_like_it(locality="Lake")
        self.assertEqual(self.problems(), dict.fromkeys(("coordinates", "minimumElevationInMeters", "maximumElevationInMeters", "verbatimCoordinates", "verbatimElevation"),
                                                        "This is still the same as for Old Mill."))
        self.assertContains(self.page, " open data-testid=\"rarely\"", count=1)
        self.send()   # it is right
        self.assertEqual(self.page.status_code, 302)
        self.one_like_it(locality="Ford", coordinates="11, 21", minimumElevationInMeters="", maximumElevationInMeters="7", verbatimCoordinates="N 11, E 21", verbatimElevation="")
        self.assertEqual(self.page.status_code, 302)

    def test_the_other_vial_says_where_things_are_too(self):
        """Even when it is the only one from there. The new one is from another event as soon as somebody changes the coordinates."""
        self.one_like_it(coordinates="10, -20")
        self.assertEqual((self.problems(), self.offers("coordinates")), ({"coordinates": "That does not look like a place in Freedonia."}, ["10.0, 20.0"]))

    def test_the_same_place_said_another_way(self):
        for place in ("Old Mill, 3 km N", "Old Mil", "Mill"):
            self.one_like_it(locality=place)
            self.assertEqual(self.page.status_code, 302, place)

    def test_in_a_vial_that_is_here_already(self):
        self.open(VIAL, self.last)
        self.send(locality="Lake", minimumElevationInMeters="", verbatimCoordinates="")
        self.assertEqual(self.problems(), {"coordinates": "This is still the same as for Old Mill."})
        self.send(locality="")   # nobody knows where it was
        self.assertSaved()
        self.open(VIAL, self.last)
        self.send(locality="Lake")   # and now somebody does
        self.assertSaved()

    def test_one_question_about_the_coordinates(self):
        self.one_like_it(locality="Lake", country="Norway", minimumElevationInMeters="", verbatimCoordinates="")
        self.assertEqual(self.problems(), {"coordinates": "This is still the same as for Old Mill."})
        self.send()   # they are, and then there is something else about them
        self.assertEqual(self.problems(), {"coordinates": "That does not look like a place in Norway."})
        self.send()
        self.assertEqual(self.page.status_code, 302)


class IsAnotherTests(SimpleTestCase):
    def test_which_names_are_of_another_place(self):
        for place, before, is_it in (("Old Mill, 3 km N", "Old Mill", False), ("mill", "Old Mill", False), ("Odl Mill", "Old Mill", False), ("Plot 2", "Plot 1", False),
                                     ("New Mill", "Old Mill", True), ("Lake", "Old Mill", True), ("Mill north", "Mill south", True)):
            self.assertIs(is_another(place, before), is_it, place)


class DistanceTests(AddPageCase):
    def there(self, *points, **event):
        for latitude, longitude in points:
            make_sample(**{"country": "Freedonia", "stateProvince": "North"} | event, decimalLatitude=latitude, decimalLongitude=longitude)

    def add(self, **typed):
        self.add_page()
        self.send(**ALL_OF_IT | {"country": "Freedonia", "stateProvince": "North", "locality": "Old Mill"} | typed)

    def test_a_place_that_is_somewhere_else(self):
        """One wrong digit is still in the right country."""
        self.there((29.7237, -82.2227), (29.73, -82.23), (29.7, -82.2), (29.6, -82.1), locality="Old Mill")
        for typed, far, instead in (("28.7237, -82.2227", "98", ["29.6, -82.1", "29.7, -82.2", "29.7237, -82.2227"]),
                                    ("29.7237, -28.2227", "5\u202f156", ["29.6, -82.1", "29.7, -82.2", "29.7237, -82.2227"]),
                                    ("29.822, -82.2227", "10", ["29.73, -82.23", "29.7237, -82.2227", "29.7, -82.2"])):
            self.add(coordinates=typed)
            self.assertEqual((self.problems(), self.offers("coordinates")),   # the nearest first
                             ({"coordinates": f"That is {far} km from where this place was so far."}, instead))
        self.add(coordinates="29.7237, 82.2227")   # that is far away too, but one question is enough
        self.assertEqual((self.problems(), self.offers("coordinates")), ({"coordinates": "That does not look like a place in Freedonia."}, ["29.7237, -82.2227"]))
        self.take("coordinates", "29.7237, -82.2227")
        self.send()
        self.assertSaved("Saved as vial 1. Write this number on it.")
        self.there((28.7237, -82.2227), locality="old mill")   # somebody else was there, and wrote it in small letters
        self.add(coordinates="28.7237, -82.2227")
        self.assertEqual(self.page.status_code, 302)

    def test_the_mistake_that_people_make_most(self):
        """There are as many places to the west as in the south: then it is the sign for the west that somebody forgot."""
        self.there((29.7, -82.2), (-29.7, 82.2), locality="New Mill")
        self.add(coordinates="29.7, 82.2")
        self.assertEqual(self.offers("coordinates"), ["29.7, -82.2"])

    def test_no_question(self):
        self.there((29.7237, -82.2227), locality="Old Mill")
        self.there((29.7237, -82.2227))   # nobody wrote down which place that was
        for typed in ({"coordinates": "29.75, -82.25"}, {"coordinates": "28.7237, -82.2227", "locality": "New Mill"}, {"coordinates": "28.7237, -82.2227", "stateProvince": "South"},
                      {"coordinates": "28.7237, -82.2227", "locality": ""}, {"coordinates": ""}):
            self.add(**typed)
            self.assertEqual(self.page.status_code, 302, typed)

    def test_another_place_with_the_same_coordinates(self):
        """Who goes on with a vial like the last one, and only writes another place."""
        self.there((29.7237, -82.2227), locality="Old Mill", minimumElevationInMeters=40)
        self.there((29.2, -82.2227), locality="New Mill")
        self.add_page(like=Event.objects.get(locality="Old Mill").vials.get().samples.get())
        self.send(scientificName="Fictus minor", individualCount="1", identifiedBy="Doe, Jane", eventDate="2017", recordedBy="Doe, Jane", locality="new mill")
        self.assertEqual(self.problems(), dict.fromkeys(("coordinates", "minimumElevationInMeters"), "This is still the same as for Old Mill."))
        self.assertEqual((self.offers("coordinates"), self.offers("minimumElevationInMeters")), (["29.2, -82.2227"], []))
        self.send()   # they know better, and there is no second question about the same
        self.assertEqual(self.page.status_code, 302)

    def test_far_from_everything_in_the_state(self):
        four = (10, 20), (10, 21), (11, 20), (11, 21)
        self.there(*four, stateProvince="South")
        self.add(coordinates="15, 20", stateProvince="South")
        self.assertEqual(self.page.status_code, 302)   # with so few places nobody knows where the state ends
        self.there(*four, (10.5, 20.5))
        self.add(coordinates="13.6, 20")
        self.assertEqual(self.page.status_code, 302)
        self.add(coordinates="18, 20", locality="New Mill")
        self.assertEqual((self.problems(), self.offers("coordinates")), ({"coordinates": "That is 489 km from everything else in North."}, []))
        self.send()   # they know better
        self.assertEqual(self.page.status_code, 302)
        self.there(*four, (10.5, 20.5), stateProvince="")
        self.add(coordinates="18, 20", stateProvince="", locality="New Mill")
        self.assertEqual(self.page.status_code, 302)   # a whole country can be large

    def test_a_state_and_a_place_with_the_same_name_in_another_country(self):
        for country, latitude in (("Freedonia", 10), ("Sylvania", 40)):
            self.there(*((latitude + n / 10, 20) for n in range(5)), country=country)
            self.there((latitude, 21), country=country, locality="Old Mill")
        self.add(country="Sylvania", locality="New Mill", coordinates="10, 20")
        self.assertEqual(self.problems(), {"coordinates": "That is 3\u202f336 km from everything else in North."})
        self.add(country="Sylvania", coordinates="10, 21")
        self.assertEqual((self.problems(), self.offers("coordinates")), ({"coordinates": "That is 3\u202f336 km from where this place was so far."}, ["40.0, 21.0"]))

    def test_when_only_the_state_or_the_country_changes(self):
        for there in ({"stateProvince": "South"}, {"country": "Sylvania"}):
            self.there(*((40 + n / 10, 20) for n in range(5)), **there)
        sample = make_sample(vial=9, country="Freedonia", stateProvince="North", decimalLatitude=10, decimalLongitude=20)
        for typed, state in (({"stateProvince": "South"}, "South"), ({"country": "Sylvania"}, "North")):
            self.open(VIAL, sample)
            self.send(**typed)
            self.assertEqual(self.problems(), {"coordinates": f"That is 3\u202f336 km from everything else in {state}."})

    def test_what_it_said_before_is_no_reason(self):
        sample = make_sample(vial=9, country="Freedonia", stateProvince="North", locality="Old Mill", decimalLatitude=1, decimalLongitude=1)
        self.open(VIAL, sample)
        self.send(coordinates="3, 3")
        self.assertEqual(self.page.status_code, 302)

    def test_what_nobody_touched_stays_as_it_is(self):
        self.there((29.7237, -82.2227), locality="Old Mill")
        sample = make_sample(vial=9, country="Freedonia", stateProvince="North", locality="Old Mill", decimalLatitude=1, decimalLongitude=1)
        self.open(VIAL, sample)
        self.send(county="Clay", fieldNotes="wet")
        self.assertEqual(self.page.status_code, 302)
        self.open(VIAL, sample)
        self.send(coordinates="1, 2")
        self.assertEqual([*self.problems()], ["coordinates"])


class OthersFromThereTests(EditPageCase):
    """What was wrong about a place in one vial is most likely wrong in the others from there."""
    def said(self, sample, **typed):
        self.open(VIAL, sample)
        self.send(**typed)
        self.assertEqual(self.page.status_code, 302, self.page.context and self.page.context["form"].errors)
        said, = get_messages(self.page.wsgi_request)
        self.client.get(self.page["Location"])
        return str(said)

    def note(self, others, place, address):
        say, need = ("says", "Does it") if others.startswith("1 ") else ("say", "Do they")
        return (f'Saved. {others} from {place} still {say} what this one said before. {need} need the same correction? '
                f'<a href="{reverse("samples")}?place={address}" class="underline hit-area">All samples from there</a>')

    def test_they_are_counted(self):
        old = dict(locality="Old Mill & Co", stateProvince="North", country="Freedonia")
        sample = make_sample(vial=1, eventDate="2017", **old)
        make_sample(vial=2, eventDate="2018", **old)
        make_sample(vial=2, sex="1 f")   # the same vial
        make_sample(vial=3, eventDate="2019", **old, county="Clay")   # is right already
        make_sample(vial=4, eventDate="2018", **old | {"country": "Sylvania"})   # another place with this name
        make_sample(vial=5, **old, gone_since="2020-01-01T00:00Z")
        editing.move(make_sample(vial=7, eventDate="2020", **old).pk, 4, self.ann)   # and nothing is left in vial 7
        self.assertEqual(self.said(sample, county="Clay"), self.note("1 other vial", "Old Mill &amp; Co", "Old+Mill+%26+Co"))
        make_sample(vial=6, eventDate="2019", **old, county="Clay")
        self.assertEqual(self.said(sample, locality="New Mill"), self.note("3 other vials", "Old Mill &amp; Co", "Old+Mill+%26+Co"))   # by the old name

    def test_when_somebody_else_made_the_same_correction_first(self):
        sample = make_sample(vial=1, locality="Old Mill", eventDate="2017")
        make_sample(vial=2, locality="Old Mill", eventDate="2018")
        self.open(VIAL, sample)
        editing.save_vial(sample.vial_id, {"county": ("", "Clay")}, self.ann)   # in another window
        self.send(county="Clay")
        self.assertSaved("There was nothing to save.")

    def test_when_there_is_nothing_to_say(self):
        sample = make_sample(vial=1, locality="Old Mill", eventDate="2017")
        make_sample(vial=2, locality="Old Mill", eventDate="2018")
        make_sample(vial=3)
        self.assertEqual(self.said(sample, eventDate="2019", fieldNotes="wet", labNotes="dry"), "Saved.")   # not about where it is
        self.assertEqual(self.said(sample, locality="Old  Mill", eventDate="2016"), "Saved.")   # a space more is no correction
        self.assertEqual(self.said(make_sample(vial=4), country="Norway"), "Saved.")   # nobody knows where that was
        together = make_sample(vial=5, locality="Mud", eventDate="2017").vial
        make_sample(vial=6, locality="Mud", eventDate="2018")
        other = make_sample(vial=7)
        type(together).objects.filter(pk=other.vial_id).update(event=together.event_id)
        self.assertEqual(self.said(other, only="this", county="Clay"), "Saved.")   # they know that it is for this one alone
        self.assertIn("Saved. 2 other vials from Mud", self.said(make_sample(vial=8, locality="Mud", eventDate="2019"), county="Clay"))


class PlaceFilterTests(BrowseCase):
    def test_all_from_one_place(self):
        for number, place in enumerate(("Old Mill", "old mill", "Old Mill road", ""), 1):
            make_sample(id=number, vial=number, locality=place, country="Freedonia")
        make_sample(id=5, vial=5, locality="Old Mill", country="Sylvania", stateProvince="South", county="Old Mill")
        make_sample(id=6, vial=6, locality="Old Mill", public=False)
        self.assertEqual(self.found(place=" Old  Mill"), [5, 2, 1])
        self.assertEqual(self.found(self.insider, place="Old Mill", country="Freedonia"), [2, 1])
        page = self.get(self.browser, place="Old Mill")
        self.assertContains(page, "Place: Old Mill</span>")
        self.assertContains(page, '<input type="hidden" name="place" value="Old Mill">')   # another filter comes on top of it
        self.assertContains(self.client.get(reverse("samples_vial", args=[5])),
                            f'<a href="{reverse("samples")}?country=Sylvania&amp;state=South&amp;place=Old+Mill" class="underline decoration-gray-300 hover:text-gray-600 hit-area">Old Mill</a>, <a')
        self.assertContains(self.client.get(reverse("samples_vial", args=[1])), "?country=Freedonia&amp;place=Old+Mill")
