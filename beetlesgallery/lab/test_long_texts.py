"""A long strange text does not keep the server busy: every pattern reads it once, and does not begin again at each of its letters."""
import time

from django.test import SimpleTestCase

from . import browse, darwin_core, forms, links, names, places, shown, written


class LongTextTests(SimpleTestCase):
    def test_every_way_to_read_a_text(self):
        ways = {"how many of each sex": darwin_core.sexes, "with a sex": darwin_core.with_a_sex,
                "in standard words": lambda text: darwin_core.in_standard_words(text, darwin_core.SEXES),
                "a name": names.words, "a day": shown.days_meant, "a day in a search": browse.day_note, "coordinates": shown.read_coordinates,
                "numbers in a search": browse.asked_numbers, "a specimen ID": links.LAB_ID.fullmatch, "a number": forms.WholeNumber().meant,
                "an elevation": forms.Metres().meant, "a state": lambda text: written.plain("stateProvince", text), "people": written._between_commas,
                "a place": lambda text: places.is_another(text, "Old Mill")}
        for piece in (" ", "9", "a", "(", "<", ".", ",", "-", "9 ", "9,", "a ", "a-", "N 9 "):
            for what, read in ways.items():
                started = time.process_time()   # not that of others on this computer
                read(piece * 50_000)   # that takes less than 0.1 s. One that begins again at each letter needs 1 to 50
                self.assertLess(time.process_time() - started, .5, f"{what}: {piece!r} again and again")
