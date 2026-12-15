"""
The game home is a calm Play-first screen with a compact hero (Play + Level/Streak/Daily goal) above a
clean three-tab workspace (Games, My stats, Community) so the page stays uncluttered on desktop and mobile.
"""
import re
from pathlib import Path

from django.test import SimpleTestCase

from beetlesgallery.beetles_app.test_game_desktop_layout import LG, block

TEMPLATES = Path(__file__).resolve().parent.parent / "templates" / "beetles"
HOME = (TEMPLATES / "game_home.html").read_text(encoding="utf-8")
RANKS = (TEMPLATES / "includes" / "game_accuracy_ranks.html").read_text(encoding="utf-8")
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

    def test_the_four_plots_in_a_row(self):
        self.assertIn("@media (min-width: 80rem) { #game-home .gh-ranks .acc-ranks { grid-template-columns: repeat(4, minmax(0, 1fr)); } }", self.lg)
        self.assertIn('<div class="acc-ranks grid grid-cols-1 sm:grid-cols-2 gap-2">', RANKS)

    def test_game_home_uses_three_clean_in_page_tabs(self):
        self.assertIn('data-testid="game-home-tabs"', HOME)
        for tab in ("games", "stats", "community"):
            self.assertIn(f'data-gh-tab="{tab}"', HOME)
            self.assertIn(f'data-gh-panel="{tab}"', HOME)
        # Games is shown by default; Stats and Community start hidden
        self.assertIn('data-gh-panel="games" class="mb-6">', HOME)
        self.assertIn('data-gh-panel="stats" class="mb-6" hidden>', HOME)
        self.assertIn('data-gh-panel="community" class="mb-6" hidden>', HOME)


class DashboardMarkupTests(SimpleTestCase):
    def test_play_and_the_tour_link_share_the_play_column(self):
        play = HOME[HOME.index('<div class="gh-play-col'):]
        play = play[:play.index("</div>")]
        self.assertIn('data-testid="play"', play)
        self.assertIn('data-testid="home-tour"', play)

    def test_level_streak_and_goal_stack_in_the_stats_column(self):
        stats = HOME[HOME.index('<div class="gh-stats-col'):HOME.index('{% if proposals_notice %}')]
        for marker in ("game_level_badge.html", 'data-testid="streak-card"', 'data-testid="daily-goal"'):
            self.assertIn(marker, stats)

    def test_community_tab_holds_board_invite_and_discussions(self):
        comm = HOME[HOME.index('data-gh-panel="community"'):HOME.index("{# qrcodejs")]
        for marker in ('data-testid="home-board"', 'data-testid="share-qr"', "game_discussions.html"):
            self.assertIn(marker, comm)

    def test_the_discovery_pop_up_is_outside_the_tabs(self):
        self.assertLess(HOME.index('data-gh-panel="community"'), HOME.index("{% if discoveries %}"))
