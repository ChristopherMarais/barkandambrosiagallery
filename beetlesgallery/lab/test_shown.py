"""How dates and places are written on the pages of the samples, and read when somebody types them."""
from datetime import date
from unittest import mock

from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from . import shown
from .models import Load, Update, days_in
from .testing import person

DAYS = {
    "2017-06-14": ["14 Jun 2017", "14 june 2017", "14. June 2017", "14Jun2017", "14-Jun-2017", "14.vi.2017", "14-VI-2017", "14 vi 2017",
                   "June 14, 2017", "Jun 14 2017", "Jun. 14, 2017", " 2017-06-14 ", "2017-6-14", "14 Jun 2017 to 14 Jun 2017",
                   "6/14/2017", "06/14/2017", "14/6/2017", "14.6.2017", "14-06-2017", "2017/06/14", "2017.6.14"],   # there is no month 14
    "2017-06-06": ["6/6/2017"],
    "2017-06": ["June 2017", "Jun 2017", "vi.2017", "2017-06", "2017-06-00", "06/2017"],
    "2017": ["2017", "2017-00-00"],
    "2017-06-14/2017-06-28": ["14 Jun 2017 to 28 Jun 2017", "14 to 28 Jun 2017", "14-28 Jun 2017", "14 – 28 June 2017", "14/28 Jun 2017",
                              "June 14-28, 2017", "14.-28.vi.2017", "2017-06-14/2017-06-28", "2017-06-14 - 2017-06-28",
                              "6/14/2017 to 6/28/2017", "14.6.2017-28.6.2017"],
    "2017-06-07/2017-06-28": ["6/7/2017 - 6/28/2017", "7/6/2017 to 28/6/2017"],   # the last day says how the first one is meant
    "2017-06-28/2017-07-02": ["28 Jun-2 Jul 2017", "28Jun-2Jul 2017", "28.vi-2.vii.2017", "28 Jun - 2 Jul 2017", "28 Jun 2017 - 2 Jul 2017"],
    "2016-12-28/2017-01-02": ["28 Dec 2016 to 2 Jan 2017", "28.xii.2016-2.i.2017"],
    "2017-05/2017-10": ["May to October 2017", "May-Oct 2017"],
    "2016/2017": ["2016 to 2017", "2016-2017", "2016/2017"],
    "2016/2017-06": ["2016 to June 2017"],
    "2016-06/2017": ["June 2016 to 2017"],
    "2017-06/2017-07-14": ["June to 14 Jul 2017"],
}
NO_DAYS = ["", "unknown", "6/7/2017", "6-7-2017", "6.7.2017", "6/7/2017 to 8/9/2017", "13/2017", "13/14/2017", "14 Jun", "June", "14 2017",
           "14 Jun 17", "6/14/17", "30 Feb 2017", "14 Juin 2017",
           "Ju 2017", "14.xiii.2017", "2017-13", "28 to 14 Jun 2017", "14 Jun 2017 to", "to", "-", "14 to 28", "summer 2017", "2017-06-14T10:00",
           "14 Jun 2017 or later", "." * 5000, "-" * 5000]
MEANT = {   # {what somebody types: what it can be, and what the page says about it}
    "6/7/2017": (["7 Jun 2017", "6 Jul 2017"], "This can be more than one day."),
    "6/7/2017 to 8/9/2017": (["7 Jun 2017 to 9 Aug 2017", "6 Jul 2017 to 8 Sep 2017"], "This can be more than one day."),
    "7-Jun-17": (["7 Jun 2017"], "Write the whole year."), "7 Jun '17 ": (["7 Jun 2017"], "Write the whole year."),
    "6/14/17": (["14 Jun 2017"], "Write the whole year."), "6/7/17": (["7 Jun 2017", "6 Jul 2017"], "Write the whole year."),
    "7 Jun 99": (["7 Jun 1999"], "Write the whole year."), "28 to 14 Jun 2017": ([], "The last day is before the first."),
    "17-06-14": (["17 Jun 2014", "14 Jun 2017"], "Write the whole year."), "99-06-14": (["14 Jun 1999"], "Write the whole year."),
    "14-06-14": (["14 Jun 2014"], "Write the whole year."), "17/06/14": (["17 Jun 2014"], "Write the whole year."),
    "2017-06-28 to 2017-06-14": ([], "The last day is before the first."), "Jul to Jun 2017": ([], "The last day is before the first."),
    "2018/2017": ([], "The last day is before the first."), "3 Mar 1985 to 28 Apr 1983": ([], "The last day is before the first."),
    "31 Jun 2017": ([], "There is no such day."), "30 Feb 2017 to 1 Jan 2016": ([], "There is no such day."), "13/14/2017": ([], "There is no such day."),
    "17": ([], ""), "some day": ([], ""), "": ([], "")}

PLACES = {
    (29.65, -82.32): ["29.65, -82.32", "29.65,-82.32", "29.65 -82.32", "+29.65; -82.32;", "29.65, −82.32", "29.65 N, 82.32 W", "29.65n 82.32w",
                      "29.65 N, -82.32 W", "29.65, 82.32 W", "N 29.65, W 82.32", "N29.65,W82.32", "N 29.65 W 82.32", "82.32 W, 29.65 N",
                      "29.65° N 82.32° W", "29.65°, -82.32°", "29°39'N 82°19.2'W", "N 29°39' W 82°19.2'",
                      "29°39.0 N; 82°19.2 W", "29°39', -82°19.2'"],
    (29.651667, -82.324722): ["29°39'06\"N 82°19'29\"W", "29° 39' 6\" N, 82° 19' 29\" W", "N29°39'06\",W82°19'29\"",
                              "N 29°39'06.0\" ,  W 82°19'29.0\"", "29◦39’06”N;82◦19’29”W",
                              "29º39′06″N 82º19′29″W", "29°39'06''N 82°19'29''W", "29°39'06\", -82°19'29\""],
    (29.738056, -82.218889): ["29 44 17 N, 82 13 08 W", "29 44 17N 82 13 8W", "N 29 44 17 W 82 13 08", "29°44'17\" N, 82 13 08 W"],
    (29.738, -82.22): ["29 44.28 N, 82 13.2 W"],
    (-7.5, 110.25): ["-7.5, 110.25", "7.5 S, 110.25 E", "S 7°30' E 110°15'", "S7.5,E110.25", "7 30 S 110 15 E"],
    (25.53448, -80.492739): ["25.534479619343966, -80.49273886421705"],
    (90, 180): ["90, 180", "90 N 180 E"],
}
NO_PLACES = ["", "29.65", "29.65,", "here", "29,65, 82,32", "95, 10", "10, 190", "29°70'N 82°W", "29°39'60\"N 82°W", "29.5°30'N 82°W",
             "-29.65 N, 82.32 W", "29.65 N, -82.32 E", "29.65 N, 82.32 N", "82.32 E, 29.65", "N 29.65 N, 82.32 W", "29.65, 82.32, 12",
             "29.65 to 82.32", "29 44 17, 82 13 08", "29 70 N, 82 13 W", "29.5 30 N, 82 13 W", " " * 5000 + "x", "1" * 5000, "N" * 5000,
             "1 " * 5000]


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

    def test_what_somebody_can_mean(self):
        for text, (days, why) in MEANT.items():
            with self.subTest(text=text):
                self.assertEqual(([shown.day(when) for when in shown.days_meant(text)], shown.why_no_day(text)), (days, why))
                self.assertIsNone(shown.read_day(text))

    def test_without_a_year_it_is_the_last_one_that_there_was(self):
        for today, text, days in (
                ("2026-12-24", "20 Dec", ["20 Dec 2026"]), ("2026-12-20", "20 Dec", ["20 Dec 2026"]), ("2026-12-19", "20 Dec", ["20 Dec 2025"]),
                ("2027-01-03", "20.xii", ["20 Dec 2026"]), ("2027-01-03", "Dec 20", ["20 Dec 2026", "December 2020"]),
                ("2026-12-24", "14-28 Jun", ["14 Jun 2026 to 28 Jun 2026"]), ("2026-06-20", "14-28 Jun", ["14 Jun 2025 to 28 Jun 2025"]),
                ("2026-12-24", "June", ["June 2026"]), ("2026-12-24", "Jun-17", ["17 Jun 2026", "June 2017"]), ("2026-12-24", "June '17", ["June 2017"]),
                ("2026-12-24", "29 Feb", []), ("2026-12-24", "31 Jun", [])):
            with self.subTest(today=today, text=text), mock.patch.object(shown.timezone, "localdate", return_value=date.fromisoformat(today)):
                self.assertEqual([shown.day(when) for when in shown.days_meant(text)], days)
                self.assertEqual(shown.why_no_day(text), "Write the year too." if days else "")
                self.assertIsNone(shown.read_day(text))

    def test_two_digits_of_a_year_are_never_a_year_to_come(self):
        this_year = timezone.localdate().year
        for year, expected in ((this_year, this_year), (this_year + 1, this_year - 99)):
            self.assertEqual(shown.days_meant(f"7 Jun {year % 100:02}"), [f"{expected}-06-07"])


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
