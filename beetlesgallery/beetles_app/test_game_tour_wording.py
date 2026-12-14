"""
Grid game tour and help wording: spell out points instead of abrupt "earns a little" / "costs" phrasing.
"""
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

PAGE = Path(settings.BASE_DIR, "beetlesgallery", "templates", "beetles", "game_play.html")


class GridTourWordingTests(SimpleTestCase):
    def setUp(self):
        self.html = PAGE.read_text(encoding="utf-8")

    def test_odd_one_out_tour_explains_skip_bonus_and_losing_points(self):
        self.assertIn("Not sure? Skip for a small bonus. A wrong pick loses points.", self.html)
        self.assertNotIn("Skip earns a little, a wrong pick costs.", self.html)

    def test_find_them_all_tour_and_help_say_wrong_tap_loses_points(self):
        self.assertIn("Leave out any you're unsure of: a wrong tap loses points, a missed one doesn't.", self.html)
        self.assertIn("A wrong tap loses points, a missed one doesn't.", self.html)
        self.assertNotIn("a wrong tap costs, a missed one doesn't.", self.html)
        self.assertNotIn("A wrong tap costs, a missed one doesn't.", self.html)
