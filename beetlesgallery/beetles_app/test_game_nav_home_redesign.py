"""
Tests for the Play section navigation and home screen redesign:
- Top Play tabs: Play, Statistics, Unlocks, Expertise, History (+ Settings for admins)
- Single-page Play home (no nested in-page tab bar, no Badges link, no Show me around under Play, no standalone Check the Source tile)
- Show me around the game lives in How it works
- Badges live under Unlocks
- Statistics combines personal stats + Leaderboard (with compact Scope select instead of stacked double tab bars)
- Check the Source integrated into the in-game mode bar in Play and Check the Source
"""
from django.urls import reverse

from beetlesgallery.beetles_app import site_sections
from beetlesgallery.beetles_app.models import KnowledgeOpenGroup
from beetlesgallery.beetles_app.test_fact_game import ReadingCase


class PlayNavAndHomeRedesignTests(ReadingCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.anna)

    def test_top_tabs_are_play_statistics_unlocks_expertise_history(self):
        tabs = site_sections.section_tabs("/game/", self.anna)
        self.assertEqual([(t["key"], t["label"]) for t in tabs], [
            ("play", "Play"),
            ("statistics", "Statistics"),
            ("unlocks", "Unlocks"),
            ("expertise", "Expertise"),
            ("history", "History"),
        ])
        for path in ("/game/leaderboard/", "/game/report/"):
            current = [t["key"] for t in site_sections.section_tabs(path, self.anna) if t["current"]]
            self.assertEqual(current, ["statistics"], path)

    def test_play_home_is_streamlined_and_tour_lives_in_how_it_works(self):
        home = self.client.get(reverse("game_home")).content.decode()
        self.assertIn('data-testid="play"', home)
        self.assertIn('data-testid="game-info-btn"', home)
        self.assertIn('data-testid="game-info-dialog"', home)
        self.assertIn('data-game-info-open', home)
        self.assertIn('aria-label="How it works"', home)
        self.assertIn("fi-rr-info", home)
        self.assertNotIn(">How it works</a>", home)
        self.assertIn('data-testid="home-games"', home)
        self.assertIn('data-testid="home-community"', home)
        self.assertIn('data-testid="share-qr"', home)
        for removed in (
            'data-testid="game-home-tabs"',
            'data-testid="home-tour"',
            'data-testid="source-game-tile"',
            'data-testid="home-board"',
            ">Badges</a>",
            "Show me around the game",
        ):
            self.assertNotIn(removed, home)

        how = self.client.get(reverse("game_how")).content.decode()
        self.assertIn('data-testid="tour-link"', how)
        self.assertIn("Show me around the game", how)

    def test_badges_live_under_unlocks(self):
        page = self.client.get(reverse("game_unlocks")).content.decode()
        self.assertIn('data-testid="unlocks-badges"', page)
        self.assertIn(">Badges</h2>", page)
        self.assertIn("of ", page)
        self.assertIn("earned", page)

    def test_statistics_combines_personal_performance_and_leaderboard_without_double_tab_bars(self):
        page = self.client.get(reverse("game_leaderboard")).content.decode()
        self.assertIn('<h1 class="page-title">Statistics</h1>', page)
        self.assertIn('data-testid="stats-personal"', page)
        self.assertIn('data-testid="accuracy-by-rank"', page)
        self.assertIn('data-testid="board-table"', page)
        # Scope is a compact select rather than a second stacked segmented tab strip above Period
        self.assertIn('<select name="tab"', page)
        self.assertIn('data-testid="lb-tabs"', page)
        self.assertIn('data-testid="periods"', page)

    def test_check_the_source_is_integrated_into_in_game_mode_bar(self):
        play = self.client.get(reverse("game_play", args=["mixed"])).content.decode()
        self.assertIn('data-testid="play-mode-source"', play)
        self.assertIn(f'href="{reverse("fact_game")}"', play)

        source = self.client.get(reverse("fact_game")).content.decode()
        self.assertIn('data-testid="fg-mode-bar"', source)
        for label in ("All modes", "Similarity", "Odd One Out", "Find Them All", "Naming", "Check the Source"):
            self.assertIn(label, source)

        # When no groups are open, Check the Source disappears from Play toolbar and mode bar hides
        KnowledgeOpenGroup.objects.all().delete()
        play_closed = self.client.get(reverse("game_play", args=["mixed"])).content.decode()
        self.assertNotIn('data-testid="play-mode-source"', play_closed)
        source_closed = self.client.get(reverse("fact_game")).content.decode()
        self.assertNotIn('data-testid="fg-mode-bar"', source_closed)

