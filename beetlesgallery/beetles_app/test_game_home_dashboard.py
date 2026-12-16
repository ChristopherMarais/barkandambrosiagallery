"""
The game home is a calm single-page Play-first screen with a compact hero (Play + Level/Streak/Daily goal),
compact game-mode summary cards, and compact Invite/Discussions links — no nested in-page tab menu, no redundant
Badges link, no tour link under Play, and no standalone Check the Source tile.
"""
import re
from pathlib import Path

from django.test import SimpleTestCase

from beetlesgallery.beetles_app.test_game_desktop_layout import LG, block

TEMPLATES = Path(__file__).resolve().parent.parent / "templates" / "beetles"
HOME = (TEMPLATES / "game_home.html").read_text(encoding="utf-8")
RANKS = (TEMPLATES / "includes" / "game_accuracy_ranks.html").read_text(encoding="utf-8")
STATS = (TEMPLATES / "game_leaderboard.html").read_text(encoding="utf-8")
STYLE = HOME[HOME.index("<style>"):HOME.index("</style>")]


class DashboardLayoutTests(SimpleTestCase):
    def setUp(self):
        self.lg = block(STYLE, LG)

    def test_one_lg_block_and_nothing_outside_it(self):
        self.assertEqual(STYLE.count(LG), 1)
        outside = re.sub(r"/\*.*?\*/", "", STYLE.replace(self.lg, ""), flags=re.S)
        self.assertNotIn("gh-", outside)

    def test_hero_and_community_layouts_on_desktop(self):
        self.assertIn("#game-home .gh-hero { display: grid; grid-template-columns: repeat(12, minmax(0, 1fr));", self.lg)
        self.assertIn("#game-home .gh-play-col { grid-column: span 7;", self.lg)
        self.assertIn("#game-home .gh-stats-col { grid-column: span 5;", self.lg)
        self.assertIn("#game-home .gh-community { display: grid;", self.lg)

    def test_the_four_plots_sit_in_a_row_on_statistics(self):
        stats_style = STATS[STATS.index("<style>"):STATS.index("</style>")]
        self.assertIn("#game-board .st-ranks .acc-ranks { grid-template-columns: repeat(4, minmax(0, 1fr));", block(stats_style, LG))
        self.assertIn('<div class="acc-ranks grid grid-cols-1 sm:grid-cols-2 gap-2">', RANKS)

    def test_game_home_has_no_nested_in_page_tab_bar_or_redundant_links(self):
        self.assertNotIn('data-testid="game-home-tabs"', HOME)
        self.assertNotIn('data-testid="home-tour"', HOME)
        self.assertNotIn("source_game_tile", HOME)
        self.assertNotIn(">Badges</a>", HOME)


class DashboardMarkupTests(SimpleTestCase):
    def test_play_button_stands_cleanly_in_the_play_column_without_tour_link(self):
        play = HOME[HOME.index('<div class="gh-play-col'):]
        play = play[:play.index("</div>")]
        self.assertIn('data-testid="play"', play)
        self.assertNotIn("Show me around", play)

    def test_level_streak_and_goal_stack_in_the_stats_column(self):
        stats = HOME[HOME.index('<div class="gh-stats-col'):HOME.index('{% if proposals_notice %}')]
        for marker in ("game_level_badge.html", 'data-testid="streak-card"', 'data-testid="daily-goal"'):
            self.assertIn(marker, stats)

    def test_home_shows_games_and_community_without_duplicate_board(self):
        self.assertIn('data-testid="home-games"', HOME)
        self.assertIn("game_split.html", HOME)
        self.assertNotIn('data-testid="home-board"', HOME)
        comm = HOME[HOME.index('data-testid="home-community"'):HOME.index("{# qrcodejs")]
        for marker in ('data-testid="share-qr"', "game_discussions.html"):
            self.assertIn(marker, comm)

    def test_the_discovery_pop_up_is_at_the_end(self):
        self.assertLess(HOME.index('data-testid="home-community"'), HOME.index("{% if discoveries %}"))
