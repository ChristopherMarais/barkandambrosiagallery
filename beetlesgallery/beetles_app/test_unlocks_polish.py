"""Levels and unlocks polish (#618): the Focus selects are labelled and the second starts disabled, and the ladder
says how far the next level is before the list of levels."""
from django.urls import reverse

from beetlesgallery.beetles_app.models import PlayerScore
from beetlesgallery.beetles_app.test_game import GameCase


class FocusFormTests(GameCase):
    def test_both_selects_are_labelled(self):
        self.client.force_login(self.user)
        page = self.client.get(reverse("game_unlocks")).content.decode()
        self.assertIn('<label for="focus-rank" class="block text-xs font-medium text-gray-500 mb-1">Rank</label>', page)
        self.assertIn('<label for="focus-value" class="block text-xs font-medium text-gray-500 mb-1">Taxon</label>', page)

    def test_the_taxon_select_starts_disabled_without_a_rank(self):
        self.client.force_login(self.user)
        page = self.client.get(reverse("game_unlocks")).content.decode()
        value_select = page[page.index('id="focus-value"'):page.index("</select>", page.index('id="focus-value"'))]
        self.assertIn("disabled", value_select)


class NextLevelLineTests(GameCase):
    def line(self):
        self.client.force_login(self.user)
        page = self.client.get(reverse("game_unlocks")).content.decode()
        start = page.index('data-testid="level-next"')
        return page[start:page.index("</p>", start)]

    def test_it_says_the_next_level_and_how_far_to_go(self):
        PlayerScore.objects.create(player=self.user, score=0, rating=0.0)
        line = self.line()
        self.assertIn("Next:", line)
        self.assertIn("pts to go", line)
        self.assertNotIn("% to go", line)

    def test_it_is_gone_at_the_top_level(self):
        from beetlesgallery.beetles_app import game_levels

        top_points = game_levels.LEVELS[-1][0]
        top_checks = game_levels.LEVEL_MIN_CHECKS[-1]
        PlayerScore.objects.create(player=self.user, score=top_points + 1000, rating=1.0, accuracy=1.0, judged=top_checks)
        self.client.force_login(self.user)
        page = self.client.get(reverse("game_unlocks")).content.decode()
        self.assertNotIn('data-testid="level-next"', page)

    def test_level_progress_bars_show_current_level_on_left_and_next_on_right(self):
        PlayerScore.objects.create(player=self.user, score=0, rating=0.0)
        self.client.force_login(self.user)
        for url in (reverse("game_unlocks"), reverse("game_home")):
            with self.subTest(url=url):
                page = self.client.get(url).content.decode()
                row_start = page.index('data-testid="level-progress-row"')
                row_end = page.index('data-testid="level-progress-to"', row_start) + 80
                row = page[row_start:row_end]
                self.assertIn('data-testid="level-progress-from">Level 1</span>', row)
                self.assertIn('data-testid="level-progress-to">Level 2</span>', row)
                self.assertLess(row.index("Level 1"), row.index('class="progress-bar'))
                self.assertLess(row.index('class="progress-bar'), row.index("Level 2"))
