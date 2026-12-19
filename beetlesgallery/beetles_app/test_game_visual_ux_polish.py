"""
Regression tests for secondary game page visual UX/UI polish and shared mobile tab fade:
1. Statistics leaderboard sticky "· you" bar (rank/username/score, viewport-gated), zero
   interactive elements inside <summary>, visible Scope/Sort/Player labels, "No checked
   answers at this rank yet." clarity, and consistent em-dash empty cells.
2. Game Home Invite/Discussions 3-column alignment, mobile daily-goal/streak consistency
   without dangling middot, standard .btn-main light-grey Play CTA, dismissible last-session banner,
   and updated "How Beetle Detective works" modal with zero prose em-dashes.
3. Mobile section tab horizontal scroll fade mask and active-tab centering in base.html.
4. History TIME PERIOD active highlight (aria-current="page"), "+1 pt" singularization
   in sessions and round rows, and mode visibility note linking to Statistics.
5. Full Performance Report (/game/me/) highlights Statistics tab (not Play) and removes
   prose em-dash.
6. Expertise distinct Great vs Expert styling, differentiated Subfamilies header vs child
   tree rows, "No checks yet" placeholder, and clarified "Naming or Distinction expert" rule.
7. How It Works full difficulty-ordered ladder (Orientation L1 through Morphology L5 and
   Fact Check L6) with zero prose em-dashes.
"""
from html.parser import HTMLParser
from pathlib import Path

from django.conf import settings
from django.template.loader import render_to_string
from django.test import SimpleTestCase
from django.urls import reverse

from beetlesgallery.beetles_app import site_sections
from beetlesgallery.beetles_app.models import PlayerScore
from beetlesgallery.beetles_app.test_game_history_filters import HistoryFilterCase
from beetlesgallery.beetles_app.test_game_scoring import ScoringCase

TEMPLATES = Path(settings.BASE_DIR) / "beetlesgallery" / "templates"


def read_template(*parts):
    return TEMPLATES.joinpath(*parts).read_text(encoding="utf-8")


class _SummaryInteractiveFinder(HTMLParser):
    """Detects interactive HTML elements (a, button, input, select, textarea) nested inside <summary>."""

    INTERACTIVE = frozenset({"a", "button", "input", "select", "textarea"})

    def __init__(self):
        super().__init__()
        self._summary_depth = 0
        self.violations = []

    def handle_starttag(self, tag, attrs):
        if tag == "summary":
            self._summary_depth += 1
        elif self._summary_depth > 0 and tag in self.INTERACTIVE:
            self.violations.append((tag, dict(attrs)))

    def handle_endtag(self, tag):
        if tag == "summary" and self._summary_depth > 0:
            self._summary_depth -= 1


class TemplateVisualPolishStaticTests(SimpleTestCase):
    def test_base_mobile_tabs_scroll_fade_and_active_centering(self):
        base = read_template("base.html")
        for marker in (
            ".page-tabs-scroll.is-fade-right:not(.is-fade-left)",
            ".page-tabs-scroll.is-fade-left:not(.is-fade-right)",
            ".page-tabs-scroll.is-fade-left.is-fade-right",
            "mask-image: linear-gradient",
            'scrollIntoView({ inline: "center", block: "nearest" })',
            "syncScrollFade",
        ):
            self.assertIn(marker, base)
        self.assertNotIn("overflow-x-hidden", base)

    def test_game_home_alignment_play_cta_dismiss_and_modal_copy(self):
        home = read_template("beetles", "game_home.html")
        # 3-column community seam alignment (no hardcoded 20rem mismatch)
        self.assertIn("grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 0.75rem;", home)
        self.assertNotIn("grid-template-columns: 20rem", home)
        # Standard .btn-main light-grey Play CTA (never dark charcoal override, keeping data-testid="play" unique)
        self.assertNotIn(".play-cta", home)
        self.assertNotIn("background-color: #374151;", home)
        play_idx = home.index('data-testid="play"')
        play_tag = home[home.rfind("<a", 0, play_idx):home.index(">", play_idx) + 1]
        self.assertIn("btn-main", play_tag)
        self.assertIn("gh-play-btn", play_tag)
        self.assertEqual(home.count('data-testid="play"'), 1)
        # Mobile daily-goal layout avoids dangling middot and aligns sibling pills
        self.assertIn('class="gh-pills grid grid-cols-1 sm:grid-cols-2 gap-3"', home)
        self.assertIn("whitespace-nowrap", home[home.index('data-testid="daily-goal"'):home.index('data-testid="daily-goal"') + 600])
        # Dismissible last session banner (keep data-testid="last-session" unique to the conditional section)
        self.assertIn('data-testid="last-session-dismiss"', home)
        self.assertIn("data-last-session-dismiss", home)
        self.assertEqual(home.count('data-testid="last-session"'), 1)
        # Info dialog embeds the full "How the game works" content directly (no separate stub link)
        modal = home[home.index('id="game-info-dialog"'):home.index("</dialog>")]
        self.assertIn("{{ game_how_modal_html }}", modal)
        self.assertNotIn('data-testid="game-how-full-link"', modal)
        self.assertNotIn("literature questions", modal)
        # Also zero prose em-dash in last-session losses dialog
        losses_dlg = home[home.index('id="last-session-losses-dialog"'):home.index("</dialog>", home.index('id="last-session-losses-dialog"'))]
        self.assertNotIn("&mdash;", losses_dlg)

    def test_game_how_reflects_full_ladder_and_zero_prose_em_dashes(self):
        how = read_template("beetles", "game_how.html")
        quick = how[how.index('data-testid="quick-start"'):how.index("</section>", how.index('data-testid="quick-start"'))]
        ordered = [
            "Aspect", "Similarity", "{{ morph_locate_name }}", "Odd One Out",
            "Fact Check", "Find Them All", "{{ morph_pair_name }}", "Naming",
        ]
        positions = [quick.index(name) for name in ordered]
        self.assertEqual(positions, sorted(positions))
        self.assertIn("Aspect, Similarity, and {{ morph_locate_name }} at level 1", quick)
        self.assertIn("Fact Check", quick)
        self.assertIn("Find Them All and {{ morph_pair_name }} at level {{ select_level }}", quick)
        # Unchecked section has no prose em-dash
        unchecked = how[how.index('id="unchecked"'):how.index("</section>", how.index('id="unchecked"'))]
        self.assertNotIn("&mdash;", unchecked)
        self.assertNotIn("\u2014", how)

    def test_fact_kind_accuracy_and_game_accuracy_use_consistent_empty_copy(self):
        fact_tbl = read_template("beetles", "includes", "fact_kind_accuracy.html")
        self.assertNotIn(">-<", fact_tbl)
        self.assertEqual(fact_tbl.count('<span class="text-gray-500">&mdash;</span>'), 2)

        acc = read_template("beetles", "includes", "game_accuracy.html")
        self.assertIn("No checked answers at this rank yet.", acc)
        self.assertNotIn("No answers at this rank yet.", acc)

    def test_game_leaderboard_sticky_bar_is_table_gated_and_populated(self):
        lb = read_template("beetles", "game_leaderboard.html")
        self.assertNotIn("pin.innerHTML = '<span>&middot; you</span><span class=\"tabular-nums\"></span>'", lb)
        self.assertNotIn('rootMargin: "0px 0px -10% 0px"', lb)
        self.assertIn('pin.dataset.testid = "board-pin-me"', lb)
        self.assertIn("boardInView && !rowInView", lb)
        self.assertIn("row.dataset.rank", lb)
        self.assertIn("row.dataset.username", lb)
        self.assertIn("row.dataset.score", lb)
        self.assertIn("lg:left-20", lb)


class LeaderboardAndReportViewTests(ScoringCase):
    def setUp(self):
        super().setUp()
        self.ann = self.player("ann")
        PlayerScore.objects.create(player=self.ann, score=500, rating=0.7, accuracy=0.7, judged=30, viewed=40)
        PlayerScore.objects.create(player=self.user, score=25, rating=0.5, accuracy=0.5, judged=10, viewed=10)
        self.client.force_login(self.user)

    def test_leaderboard_has_zero_interactive_children_inside_summary_and_keeps_profile_links(self):
        html = self.client.get(reverse("game_leaderboard"), {"period": "all"}).content.decode()
        finder = _SummaryInteractiveFinder()
        finder.feed(html)
        self.assertEqual(finder.violations, [], f"Interactive elements inside <summary>: {finder.violations}")
        self.assertIn(f'href="{reverse("game_profile", args=[self.ann.id])}"', html)
        self.assertIn('data-testid="board-row-profile"', html)
        # User's own row carries rank, username, and labeled score attributes for the sticky bar
        self.assertIn('data-board-me="1"', html)
        self.assertIn('data-rank="#2"', html)
        self.assertIn(f'data-username="{self.user.username}"', html)
        self.assertIn('data-score="25 pts"', html)

    def test_leaderboard_top_filters_have_visible_labels(self):
        html = self.client.get(reverse("game_leaderboard")).content.decode()
        start = html.index('id="board-filter-form"')
        form = html[start:html.index("</form>", start)]
        for for_id, text in (("board-search", "Player"), ("board-tab", "Scope"), ("board-sort", "Sort by")):
            self.assertIn(f'<label for="{for_id}" class="block text-xs font-medium text-gray-500 mb-1">{text}</label>', form)

    def test_game_report_highlights_statistics_tab_and_removes_prose_em_dash(self):
        section, tab = site_sections.find("/game/me/")
        self.assertEqual((section.key, tab.key), ("game", "statistics"))
        tabs = site_sections.section_tabs("/game/me/", self.user)
        self.assertEqual([t["key"] for t in tabs if t["current"]], ["statistics"])

        html = self.client.get(reverse("game_report")).content.decode()
        # Both desktop and mobile tab strips mark Statistics active (never Play)
        for testid in ("tab-game-statistics", "mobile-tab-game-statistics"):
            idx = html.index(f'data-testid="{testid}"')
            tag = html[html.rfind("<a", 0, idx):html.index(">", idx) + 1]
            self.assertIn("tab-segment-active", tag, testid)
            self.assertIn('aria-current="page"', tag, testid)
        for testid in ("tab-game-play", "mobile-tab-game-play"):
            idx = html.index(f'data-testid="{testid}"')
            tag = html[html.rfind("<a", 0, idx):html.index(">", idx) + 1]
            self.assertIn("tab-segment-inactive", tag, testid)
            self.assertNotIn('aria-current="page"', tag, testid)
        self.assertIn("trusted to label them without review.", html)
        self.assertNotIn("without review &mdash;", html)

    def test_expertise_page_distinguishes_expert_legend_header_and_empty_placeholder(self):
        html = self.client.get(f"{reverse('game_expertise')}?panel=1").content.decode()
        self.assertIn('data-testid="legend-not-yet"', html)
        self.assertIn('data-testid="expertise-gradient"', html)
        self.assertIn('linear-gradient(90deg, #ef4444 0%, #f97316 33%, #facc15 66%, #22c55e 100%)', html)
        self.assertIn('inline-flex items-center gap-2 py-1 font-semibold text-gray-900" data-testid="legend-expert"', html)
        self.assertNotIn('bg-green-100 border border-green-200 font-semibold text-green-900" data-testid="legend-expert"', html)
        self.assertLess(html.index('data-testid="legend-not-yet"'), html.index('data-testid="expertise-gradient"'))
        self.assertLess(html.index('data-testid="expertise-gradient"'), html.index('data-testid="legend-expert"'))
        self.assertIn('data-testid="expertise-root"', html)
        self.assertIn('class="space-y-2 pl-3 border-l-2 border-gray-200" id="tree"', html)
        self.assertIn('data-testid="no-checks">No checks yet</span>', html)
        self.assertNotIn("&ndash;", html[html.index('data-testid="expertise-root"'):])
        self.assertNotIn('data-testid="expertise-rule"', html)
        self.assertNotIn('data-testid="expertise-why"', html)
        self.assertNotIn("Either one, in a taxon:", html)
        home_html = self.client.get(reverse("game_home")).content.decode()
        modal = home_html[home_html.index('id="game-info-dialog"'):home_html.index("</dialog>")]
        self.assertIn("Naming or Distinction expert, in a taxon:", modal)

    def test_home_streak_and_goal_match_weight_when_both_zero(self):
        html = self.client.get(reverse("game_home")).content.decode()
        start = html.index('data-testid="streak-card"')
        streak_block = html[start:html.index("</a>", start)]
        # When streak is 0, don't wash out "0 day streak" with opacity-60 next to "0 beetles today"
        self.assertNotIn("opacity-60", streak_block)


class HistoryPolishTests(HistoryFilterCase):
    def test_time_period_segmented_control_uses_aria_current_page(self):
        for query, expected_label in (
            ("", "Today"),
            ("?day=today", "Today"),
            ("?day=month", "This month"),
            ("?day=year", "This year"),
            ("?day=all", "All time"),
        ):
            with self.subTest(query=query):
                html = self.history(query).content.decode()
                start = html.index('data-testid="day-filter"')
                nav = html[start:html.index("</nav>", start)]
                self.assertIn('aria-current="page"', nav)
                self.assertNotIn('aria-current="true"', nav)
                self.assertNotIn("Streak", nav)
                # Active segment matches the expected period label
                active_idx = nav.index('aria-current="page"')
                active_a = nav[nav.rfind("<a", 0, active_idx):nav.index("</a>", active_idx)]
                self.assertIn("tab-segment-active", active_a)
                self.assertIn(f">{expected_label}", active_a)

    def test_singular_one_point_renders_as_pt_and_plural_as_pts(self):
        self.session(["classify"], points=1.0)
        self.session(["pair"], points=2.0)
        html = self.history().content.decode()
        self.assertIn("+1 pt</span>", html)
        self.assertIn("+1 pt so far", html)
        self.assertNotIn("+1 pts", html)
        self.assertIn("+2 pts</span>", html)
        self.assertIn("+2 pts so far", html)

        # Summary line uses singular "+1 pt" when filtered to the 1-point game
        filtered = self.history("?game=classify").content.decode()
        summary = filtered[filtered.index('data-testid="history-summary"'):filtered.index('data-testid="sessions"')]
        self.assertIn("+1 pt", summary)
        self.assertNotIn("+1 pts", summary)

    def test_history_lists_all_eight_modes_without_obsolete_disclaimer(self):
        html = self.history().content.decode()
        self.assertNotIn('data-testid="history-modes-note"', html)
        start = html.index('data-testid="game-filter"')
        nav = html[start:html.index("</nav>", start)]
        for mode in (
            "Aspect",
            "Similarity",
            "Morphology Map",
            "Odd One Out",
            "Fact Check",
            "Find Them All",
            "Morphology Picker",
            "Naming",
        ):
            self.assertIn(mode, nav)

    def test_game_accuracy_partial_renders_checked_copy(self):
        html = render_to_string("beetles/includes/game_accuracy.html", {
            "standing": {"rank": "species", "title": "Species", "players": 0, "bins": [], "average": None, "me": None, "empty": True},
        })
        self.assertIn("No checked answers at this rank yet.", html)
        self.assertNotIn("No answers at this rank yet.", html)

    def test_home_last_session_renders_dismiss_button(self):
        rnd = self.session(["classify"], points=1.0)
        # Set session marker so game_home shows the last-session banner
        session = self.client.session
        session["game_last_session"] = {"since": (rnd.finished_at.timestamp() - 60), "until": None}
        session.save()
        html = self.client.get(reverse("game_home")).content.decode()
        self.assertIn('data-testid="last-session"', html)
        self.assertIn('data-testid="last-session-dismiss"', html)
