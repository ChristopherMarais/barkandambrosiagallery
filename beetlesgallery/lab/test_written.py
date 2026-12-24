"""What others wrote before: to choose from, to write it the same way again, and to notice what is almost the same."""
from django.test import TestCase

from . import written
from .testing import make_sample
from .written import as_others_wrote, is_the_same_person, places_called, to_choose_from


class ToChooseFromTests(TestCase):
    def test_the_same_thing_is_there_once(self):
        """The way that most people wrote it."""
        for number, county in enumerate(("Clay County", "Clay County", "Clay", "Clay Co.", "Mud", "Colorado"), 1):
            make_sample(vial=number, county=county)
        self.assertEqual(to_choose_from("county"), ["Clay County", "Colorado", "Mud"])
        for place in ("Mill Creek", "Creek Mill"):
            make_sample(locality=place)
        self.assertEqual(to_choose_from("locality"), ["Creek Mill", "Mill Creek"])   # the order says something, unlike in a person's name

    def test_people_in_any_order(self):
        """Also those who only identified something, or were one of many."""
        for collector in ("Doe, Jane", "Doe, Jane", "Jane Doe", "Roe, Rick; Ames, Bo"):
            make_sample(recordedBy=collector)
        make_sample(identifiedBy="Poe, Ann")
        self.assertEqual(to_choose_from("recordedBy"), ["Doe, Jane", "Roe, Rick; Ames, Bo", "Roe, Rick", "Ames, Bo", "Poe, Ann"])

    def test_no_mistake_and_no_doubt(self):
        """A mistake is what hardly anybody wrote, and almost the same as something that was often written."""
        for text, times in (("Old Milltown", 3), ("Old Miltown", 2), ("Mudd", 3), ("Plot 1", 3), ("Plot 2", 1), ("Mill, east side", 3), ("Mill, west side", 1), ("Swamp?", 4)):
            for _ in range(times):
                make_sample(locality=text)
        self.assertEqual(to_choose_from("locality"), ["Mill, east side", "Mudd", "Old Milltown", "Plot 1", "Mill, west side", "Plot 2"])
        make_sample(locality="Old Miltown")   # by now it can be a place of its own
        self.assertIn("Old Miltown", to_choose_from("locality"))
        for collector, times in (("Doe, Jane", 3), ("Doe, Janne", 1), ("Doe, Jane?", 1), ("Roe, Rick?; Poe, Ann", 1)):
            for _ in range(times):
                make_sample(recordedBy=collector)
        self.assertEqual(to_choose_from("identifiedBy"), ["Doe, Jane", "Poe, Ann"])


class PeopleTests(TestCase):
    """One person under two names is two collectors in every list."""
    @classmethod
    def setUpTestData(cls):
        for collector, times in (("Doe, Jane", 3), ("Roe, Rick", 4), ("Roe, Rita", 3), ("Berg; Anders", 3), ("Brandt and Sons", 1), ("Lund, Åse", 3)):
            for _ in range(times):
                make_sample(recordedBy=collector)

    def test_who_is_meant(self):
        for text, said, instead in (
                ("Doe, Jane", "Doe, Jane", []), ("doe,  jane", "Doe, Jane", []), ("Jane Doe", "Jane Doe", ["Doe, Jane"]), ("J. Doe", "J. Doe", ["Doe, Jane"]),
                ("Doe, J", "Doe, J", ["Doe, Jane"]), ("Doe, Janne", "Doe, Janne", ["Doe, Jane"]), ("Lund, Ase", "Lund, Ase", ["Lund, Åse"]),
                ("Roe, R.", "Roe, R.", ["Roe, Rick", "Roe, Rita"]),   # it can be both of them
                ("Doe", "Doe", ["Doe, Jane"]), ("Moe, Jane", "Moe, Jane", ["Doe, Jane"]), ("Moe, Joan", "Moe, Joan", []), ("Somebody Else", "Somebody Else", [])):
            with self.subTest(text=text):
                self.assertEqual(as_others_wrote("recordedBy", text, ""), (said, instead))
                self.assertEqual(as_others_wrote("identifiedBy", text, ""), (said, instead))   # the same people

    def test_more_than_one(self):
        """The lab has ";" between them."""
        for text, said, instead in (
                ("Doe, Jane; Roe, Rick", "Doe, Jane; Roe, Rick", []), ("doe, jane;roe, rick", "Doe, Jane; Roe, Rick", []),
                ("Doe, Jane & Roe, Rick", "Doe, Jane & Roe, Rick", ["Doe, Jane; Roe, Rick"]), ("J. Doe and R. Lund", "J. Doe and R. Lund", []),
                ("Rick Roe and Jane Doe", "Rick Roe and Jane Doe", ["Roe, Rick; Doe, Jane"]), ("Jane Doe; Poe, Ann", "Jane Doe; Poe, Ann", ["Doe, Jane; Poe, Ann"]),
                ("Brandt and Sons", "Brandt and Sons", []), ("Sand and Gravel Ltd", "Sand and Gravel Ltd", [])):   # "and" can be a part of a name
            with self.subTest(text=text):
                self.assertEqual(as_others_wrote("recordedBy", text, ""), (said, instead))

    def test_more_than_one_with_something_else_between_them(self):
        """It stays as they typed it until they say so: a comma is also in the name of one person."""
        for text, instead in (("Jane Doe, Rick Roe", ["Doe, Jane; Roe, Rick"]), ("Doe, Jane, Roe, Rick", ["Doe, Jane; Roe, Rick"]), ("Doe, Jane Roe, Rick", ["Doe, Jane; Roe, Rick"]),
                              ("Jane Doe / Rick Roe", ["Doe, Jane; Roe, Rick"]), ("New, Ann, Newer, Bo", ["New, Ann; Newer, Bo"]), ("Doe, Jane; Roe, Rick, New, Ann", ["Doe, Jane; Roe, Rick; New, Ann"]),
                              ("van der Berg, Jo", []), ("New, J. R., Jr.", []), ("New, Ann, Bo", []), ("Doe, Jane,", ["Doe, Jane"])):
            with self.subTest(text=text):
                self.assertEqual(as_others_wrote("recordedBy", text, ""), (text, instead))

    def test_two_people_with_almost_the_same_name(self):
        for collector, times in (("Lundh, Eva", 4), ("Lundt, Eva", 3), ("Poe, Ann", 1)):
            for _ in range(times):
                make_sample(recordedBy=collector)
        self.assertEqual(as_others_wrote("recordedBy", "Lundt, Eva", ""), ("Lundt, Eva", []))   # used often enough to be right
        self.assertEqual(as_others_wrote("recordedBy", "Lundhh, Eva", ""), ("Lundhh, Eva", ["Lundh, Eva"]))
        self.assertEqual(as_others_wrote("recordedBy", "Ann Poe", ""), ("Ann Poe", ["Poe, Ann"]))   # once is enough for the other way round

    def test_a_dot_is_no_other_person(self):
        """No question about it either: it gets the way that most people wrote it."""
        for collector in ("Lane, P.; et al.", "Lane, P.", "Lane, P"):
            make_sample(recordedBy=collector)
        for text, said in (("Lane, P", "Lane, P."), ("lane,  P", "Lane, P."), ("Doe, Jane; et al", "Doe, Jane; et al."), ("Lane P.", "Lane P.")):
            with self.subTest(text=text):
                self.assertEqual(as_others_wrote("recordedBy", text, "")[0], said)
        self.assertEqual(as_others_wrote("recordedBy", "Lane, P", ""), ("Lane, P.", []))
        self.assertEqual(as_others_wrote("recordedBy", "Lane, P", "Lane, P."), ("Lane, P", []))   # who corrects the dot has the last word

    def test_the_same_person(self):
        for one, other, are in (("Doe, Jane", "Jane Doe", True), ("J. Jones", "Jones, Jim", True), ("K. Jones", "Jones, Jim", False), ("J. A. Doe", "Doe, Jane", False), ("Doe, J.", "Doe, Jane A.", True), ("J. D.", "Doe, Jane", False),
                                ("", "Doe, Jane", False), ("Doe, Jane", "Doe, John", False), ("Åse Lund", "Lund, Ase", True)):
            with self.subTest(one=one, other=other):
                self.assertEqual(is_the_same_person(one, other), are)


class OtherWordsTests(TestCase):
    def test_a_mistake_that_was_made_before(self):
        """What is there once or twice can be the mistake itself. What somebody only corrects is theirs to say."""
        for county, times in (("Clayton", 3), ("Claytonn", 2)):
            for _ in range(times):
                make_sample(county=county)
        self.assertEqual(as_others_wrote("county", "claytonn", ""), ("Claytonn", ["Clayton"]))
        self.assertEqual(as_others_wrote("county", "claytonn", "Claytonn"), ("claytonn", []))
        make_sample(county="Claytonn")
        self.assertEqual(as_others_wrote("county", "claytonn", ""), ("Claytonn", []))
        self.assertEqual(as_others_wrote("county", "", "Clayton"), ("", []))

    def test_a_dot_says_something_only_in_a_number(self):
        for _ in range(3):
            make_sample(locality="Ft. Old Mill, 1.5 km N.")
        self.assertEqual(as_others_wrote("locality", "ft old mill, 1.5 km N", ""), ("Ft. Old Mill, 1.5 km N.", []))
        self.assertEqual(as_others_wrote("locality", "Ft. Old Mill, 15 km N.", ""), ("Ft. Old Mill, 15 km N.", []))

    def test_two_that_only_look_alike(self):
        for state in ("North Carolina", "East Devon", "Western Province"):
            for _ in range(3):
                make_sample(stateProvince=state)
        for state, instead in (("South Carolina", []), ("West Devon", []), ("Noth Carolina", ["North Carolina"]), ("East Devvon", ["East Devon"]), ("Weston", []),
                               ("Eastern Province", []), ("Wéstern", ["Western Province"])):
            with self.subTest(state=state):
                self.assertEqual(as_others_wrote("stateProvince", state, ""), (state, instead))
        self.assertEqual(as_others_wrote("stateProvince", "NorthCarolina", ""), ("North Carolina", []))   # only a space: nothing to ask about

    def test_the_way_that_most_people_wrote_it_is_offered(self):
        for county, times in (("Clayton", 3), ("Clayton County", 5)):
            for _ in range(times):
                make_sample(county=county)
        self.assertEqual(as_others_wrote("county", "Claytonn", ""), ("Claytonn", ["Clayton County"]))
        self.assertEqual(as_others_wrote("county", "Clayton Co.", ""), ("Clayton Co.", ["Clayton County"]))


class PlacesTests(TestCase):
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
        for called in ("Old Mill", "  old   MILL "):
            self.assertEqual(places_called(called), [lier, {"country": "United States", "stateProvince": "Ohio"}])
        self.assertEqual(places_called("Old Mill", most=1), [lier])
        make_sample(locality="Lone Mill")   # nothing else is known about it
        for called in ("", "Old", "New Mill", "Lone Mill"):
            self.assertEqual(places_called(called), [])

    def test_only_a_few(self):
        for country in ("Norway", "Sweden", "Finland", "Denmark"):
            self.there(country=country)
        self.assertEqual([place["country"] for place in places_called("Old Mill")], ["Denmark", "Finland", "Norway"])


class ColumnsTests(TestCase):
    def test_which_fields_people_write_again_and_again(self):
        self.assertLessEqual({"country", "county", "locality", "recordedBy", "identifiedBy", "preparations", "project"}, written.AGAIN)
        self.assertFalse({"scientificName", "labNotes", "fieldNotes", "individualCount", "eventDate"} & written.AGAIN)
