"""How dates and places are written on the pages of the samples, and read when somebody types them."""
from django.test import SimpleTestCase, TestCase

from . import shown
from .models import Load, Update, days_in
from .testing import person

DAYS = {
    "2017-06-14": ["14 Jun 2017", "14 june 2017", "14. June 2017", "14Jun2017", "14-Jun-2017", "14.vi.2017", "14-VI-2017", "14 vi 2017",
                   "June 14, 2017", "Jun 14 2017", "Jun. 14, 2017", " 2017-06-14 ", "2017-6-14", "14 Jun 2017 to 14 Jun 2017"],
    "2017-06": ["June 2017", "Jun 2017", "vi.2017", "2017-06", "2017-06-00"],
    "2017": ["2017", "2017-00-00"],
    "2017-06-14/2017-06-28": ["14 Jun 2017 to 28 Jun 2017", "14 to 28 Jun 2017", "14-28 Jun 2017", "14 – 28 June 2017", "14/28 Jun 2017",
                              "June 14-28, 2017", "14.-28.vi.2017", "2017-06-14/2017-06-28", "2017-06-14 - 2017-06-28"],
    "2017-06-28/2017-07-02": ["28 Jun-2 Jul 2017", "28Jun-2Jul 2017", "28.vi-2.vii.2017", "28 Jun - 2 Jul 2017", "28 Jun 2017 - 2 Jul 2017"],
    "2016-12-28/2017-01-02": ["28 Dec 2016 to 2 Jan 2017", "28.xii.2016-2.i.2017"],
    "2017-05/2017-10": ["May to October 2017", "May-Oct 2017"],
    "2016/2017": ["2016 to 2017", "2016-2017", "2016/2017"],
    "2016/2017-06": ["2016 to June 2017"],
    "2016-06/2017": ["June 2016 to 2017"],
    "2017-06/2017-07-14": ["June to 14 Jul 2017"],
}
NO_DAYS = ["", "unknown", "6/7/2017", "6-7-2017", "6.7.2017", "06/2017", "14 Jun", "June", "14 2017", "14 Jun 17", "30 Feb 2017", "14 Juin 2017",
           "Ju 2017", "14.xiii.2017", "2017-13", "28 to 14 Jun 2017", "14 Jun 2017 to", "to", "-", "14 to 28", "summer 2017", "2017-06-14T10:00",
           "14 Jun 2017 or later", "." * 5000, "-" * 5000]

PLACES = {
    (29.65, -82.32): ["29.65, -82.32", "29.65,-82.32", "29.65 -82.32", "+29.65; -82.32;", "29.65, −82.32", "29.65 N, 82.32 W", "29.65n 82.32w",
                      "29.65 N, -82.32 W", "29.65, 82.32 W", "N 29.65, W 82.32", "N29.65,W82.32", "N 29.65 W 82.32", "82.32 W, 29.65 N",
                      "29.65° N 82.32° W", "29.65°, -82.32°", "29°39'N 82°19.2'W", "N 29°39' W 82°19.2'",
                      "29°39.0 N; 82°19.2 W", "29°39', -82°19.2'"],
    (29.651667, -82.324722): ["29°39'06\"N 82°19'29\"W", "29° 39' 6\" N, 82° 19' 29\" W", "N29°39'06\",W82°19'29\"",
                              "N 29°39'06.0\" ,  W 82°19'29.0\"", "29◦39’06”N;82◦19’29”W",
                              "29º39′06″N 82º19′29″W", "29°39'06''N 82°19'29''W", "29°39'06\", -82°19'29\""],
    (-7.5, 110.25): ["-7.5, 110.25", "7.5 S, 110.25 E", "S 7°30' E 110°15'", "S7.5,E110.25"],
    (25.53448, -80.492739): ["25.534479619343966, -80.49273886421705"],
    (90, 180): ["90, 180", "90 N 180 E"],
}
NO_PLACES = ["", "29.65", "29.65,", "here", "29,65, 82,32", "95, 10", "10, 190", "29°70'N 82°W", "29°39'60\"N 82°W", "29.5°30'N 82°W",
             "-29.65 N, 82.32 W", "29.65 N, -82.32 E", "29.65 N, 82.32 N", "82.32 E, 29.65", "N 29.65 N, 82.32 W", "29.65, 82.32, 12",
             "29.65 to 82.32", " " * 5000 + "x", "1" * 5000, "N" * 5000, "1 " * 5000]


class DayTests(SimpleTestCase):
    def test_it_is_read_the_way_people_write_it(self):
        for when, ways in DAYS.items():
            for text in ways:
                with self.subTest(text=text):
                    self.assertEqual(shown.read_day(text), when)

    def test_what_is_on_the_page_can_be_typed(self):
        for when in DAYS:
            self.assertTrue(days_in(when))
            self.assertEqual(shown.read_day(shown.day(when)), when)

    def test_nobody_guesses_what_is_meant(self):
        """6/7/2017 is a day in June for some, and in July for others."""
        for text in NO_DAYS:
            with self.subTest(text=text[:40]):
                self.assertIsNone(shown.read_day(text))

    def test_the_last_day_is_not_before_the_first(self):
        for text in ("28 to 14 Jun 2017", "2017-06-28 to 2017-06-14", "Jul to Jun 2017", "2018/2017", "3 Mar 1985 to 28 Apr 1983"):
            with self.subTest(text=text):
                self.assertTrue(shown.is_backwards(text))
        for text in ("14 to 28 Jun 2017", "14 Jun 2017", "", "6/7/2017", "30 Feb 2017 to 1 Jan 2016", "some day"):
            with self.subTest(text=text):
                self.assertFalse(shown.is_backwards(text))


class PlaceTests(SimpleTestCase):
    def test_it_is_read_the_way_people_copy_it(self):
        for place, ways in PLACES.items():
            for text in ways:
                with self.subTest(text=text):
                    self.assertEqual(shown.read_coordinates(text), place)
            self.assertEqual(shown.read_coordinates(shown.coordinates(place)), place)

    def test_what_is_no_place_on_earth_or_not_clear(self):
        for text in NO_PLACES:
            with self.subTest(text=text[:40]):
                self.assertIsNone(shown.read_coordinates(text))

    def test_small_numbers_are_written_out(self):
        self.assertEqual(shown.coordinates((0.00001, -120.0)), "0.00001, -120.0")


class UpdateTests(TestCase):
    def test_what_happened_here_is_in_our_words(self):
        update = Update.objects.create(table=Update.VIAL, number=7, kind="updated", by=person("ann"), values={
            "eventDate": ["2017-06", "2017-06-14/2017-06-28"], "public_from": [None, "always"], "minimumElevationInMeters": [None, 0],
            "coordinates": ["", "29.65, -82.32"], "preparations": ["pinned", ""]})
        [said] = shown.updates([update])
        self.assertEqual((said["at_the_lab"], said["record"], said["by"].username, said["kind"]), (False, None, "ann", "Updated"))
        self.assertEqual(said["values"], [   # in the order of the tables
            ("Coordinates", "", "29.65, -82.32"), ("Elevation (m)", "", "0"), ("Collected on", "June 2017", "14 Jun 2017 to 28 Jun 2017"),
            ("Kept in", "pinned", ""), ("Public", "no", "yes")])
        for days, text in (((None, "2027-01-31"), ("no", "from 31 Jan 2027")), (("2027-01-31", None), ("from 31 Jan 2027", "no"))):
            update.values = {"public_from": days}
            self.assertEqual(shown.updates([update])[0]["values"], [("Public", *text)])

    def test_what_happened_at_the_lab_is_as_the_lab_wrote_it(self):
        update = Update.objects.create(table="resources", number=7, kind="updated", load=Load.objects.create(file_name="copy.sqlite"), values={
            "eventDate": ["2017-06-14", "2017-06-00"], "uffeIsPublic": [None, 0], "sex": ["f", None], "newColumn": ["a", "b"]})
        [said] = shown.updates([update])
        self.assertEqual((said["at_the_lab"], said["record"], said["by"]), (True, 7, None))
        self.assertEqual(said["values"], [("Public", "", "0"), ("Collected on", "2017-06-14", "2017-06-00"), ("Sex", "f", ""), ("newColumn", "a", "b")])
