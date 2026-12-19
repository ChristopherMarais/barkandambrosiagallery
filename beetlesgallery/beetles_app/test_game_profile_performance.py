"""
Tests for enriched player profiles, self-profile routing to Statistics (with Beetles seen),
and unhighlighted game section tabs when viewing another player's profile, performance report, or expertise.
"""
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.urls import reverse
from django.utils import timezone

from beetlesgallery.beetles_app import access_switches, areas, site_sections
from beetlesgallery.beetles_app.models import PlayerScore, PlayerSkill, RetroCredit
from beetlesgallery.beetles_app.test_auth_and_theme_rules import _find_prose_dash_lines
from beetlesgallery.beetles_app.test_game import AFFINIS
from beetlesgallery.beetles_app.test_game_scoring import ScoringCase

TEMPLATES_DIR = Path(settings.BASE_DIR) / "beetlesgallery" / "templates"


class GameProfilePerformanceAndTabsTests(ScoringCase):
    def setUp(self):
        super().setUp()
        self.other = self.player("other_player")
        self.viewer = self.player("viewer_player")
        PlayerScore.objects.update_or_create(
            player=self.other,
            defaults={"score": 120.0, "rating": 0.65, "accuracy": 0.78, "judged": 20, "viewed": 47},
        )
        PlayerScore.objects.update_or_create(
            player=self.viewer,
            defaults={"score": 30.0, "rating": 0.5, "accuracy": 0.60, "judged": 10, "viewed": 19},
        )

    def _assert_no_game_tab_active(self, html):
        for testid in (
            "tab-game-play",
            "tab-game-statistics",
            "tab-game-unlocks",
            "tab-game-history",
            "mobile-tab-game-play",
            "mobile-tab-game-statistics",
            "mobile-tab-game-unlocks",
            "mobile-tab-game-history",
        ):
            self.assertIn(f'data-testid="{testid}"', html)
            idx = html.index(f'data-testid="{testid}"')
            tag = html[html.rfind("<a", 0, idx):html.index(">", idx) + 1]
            self.assertIn("tab-segment-inactive", tag, testid)
            self.assertNotIn("tab-segment-active", tag, testid)
            self.assertNotIn('aria-current="page"', tag, testid)
        self.assertNotIn('data-testid="tab-game-expertise"', html)
        self.assertNotIn('data-testid="mobile-tab-game-expertise"', html)

    def test_self_profile_redirects_to_statistics_and_shows_beetles_seen(self):
        self.client.force_login(self.viewer)
        res = self.client.get(reverse("game_profile", args=[self.viewer.id]))
        self.assertRedirects(
            res,
            f"{reverse('game_leaderboard')}#stats-personal",
            fetch_redirect_response=False,
        )

        stats_html = self.client.get(reverse("game_leaderboard"), {"period": "all"}).content.decode()
        self.assertIn('id="stats-personal"', stats_html)
        self.assertIn('data-testid="stats-beetles-seen"', stats_html)
        seen_idx = stats_html.index('data-testid="stats-beetles-seen"')
        seen_tile = stats_html[seen_idx:stats_html.index("</div>\n", seen_idx) + 200]
        self.assertIn("Beetles seen", seen_tile)
        self.assertIn("19", seen_tile)

        # Own row links straight to Statistics personal section; other player links to their profile
        self.assertIn(f'href="{reverse("game_leaderboard")}#stats-personal"', stats_html)
        self.assertIn(f'href="{reverse("game_profile", args=[self.other.id])}"', stats_html)

    def test_other_players_profile_shows_performance_unlocks_summary_and_existing_profile_info(self):
        roi_ok = self.roi(self.t_affinis)
        roi_miss = self.roi(self.t_affinis)
        ans_ok = self.answer(self.other, roi_ok, AFFINIS, when=timezone.now())
        self.points(ans_ok)
        self.points(self.answer(self.other, roi_miss, dict(AFFINIS, species="wrong"), when=timezone.now() - timedelta(days=40)))
        PlayerScore.objects.filter(player=self.other).update(score=120.0, viewed=47, accuracy=0.78, judged=20)
        PlayerSkill.objects.create(
            player=self.other, rank="species", branch="Xyleborus", correct=18, judged=20, lower_bound=0.75, proven=True,
        )
        RetroCredit.objects.create(
            answer=ans_ok,
            player=self.other,
            points_before=0.0,
            points_after=8.0,
            validated_name="Xyleborus affinis",
            validated_at=timezone.now(),
        )

        self.client.force_login(self.viewer)
        res = self.client.get(reverse("game_profile", args=[self.other.id]))
        self.assertEqual(res.status_code, 200)
        html = res.content.decode()

        # Existing profile info + Beetles seen
        self.assertIn("other_player", html)
        self.assertIn('data-testid="profile-beetles-seen"', html)
        self.assertIn("47", html)
        self.assertIn('data-testid="stat-chips"', html)
        self.assertIn('data-testid="identification-expert-in"', html)
        self.assertIn("Xyleborus", html)
        self.assertIn("Badges", html)

        # Unlocks summary card with progress bar, developmental transition phrase, and unlocked perks
        self.assertIn('data-testid="profile-unlocks-summary"', html)
        self.assertIn('data-testid="profile-level-progress-row"', html)
        self.assertIn('data-testid="profile-level-progress-detail"', html)
        self.assertIn("to pupate", html)
        self.assertIn('data-testid="profile-unlocked-perks"', html)
        self.assertIn("Aspect", html)
        self.assertIn("Similarity", html)

        # Performance page sections (headline metrics, accuracy-by-rank plots, 8 mode summaries + modals, losses, retro, rank table)
        self.assertIn('data-testid="profile-performance"', html)
        self.assertIn('data-testid="stats-submitted-for-review"', html)
        self.assertIn('data-testid="profile-accuracy"', html)
        self.assertIn('data-testid="stats-difficulty-level"', html)
        self.assertIn('data-testid="accuracy-by-rank"', html)
        self.assertIn('data-testid="stats-game-modes"', html)
        self.assertIn('data-testid="mode-summary-btn-classify"', html)
        self.assertIn('data-testid="mode-summary-btn-orient"', html)
        self.assertNotIn('data-testid="mode-modal-play-classify"', html)
        self.assertIn('data-testid="stats-more-details"', html)
        self.assertIn("Where points were lost", html)
        self.assertIn("Last six months", html)
        self.assertIn('data-testid="stats-retroactive"', html)
        self.assertIn('data-testid="profile-rank-table"', html)
        self.assertIn("game_mode_modals.js", html)

        # Third-person wording on accuracy marker & modal copy (not "You")
        self.assertNotIn('data-testid="accuracy-you-label">You<', html)

    def test_no_game_tab_highlighted_when_viewing_another_players_pages(self):
        # site_sections.section_tabs returns zero active tabs on /game/players/... paths
        for path in (
            reverse("game_profile", args=[self.other.id]),
            reverse("game_player_report", args=[self.other.id]),
            reverse("game_player_expertise", args=[self.other.id]),
        ):
            tabs = site_sections.section_tabs(path, self.staff)
            self.assertTrue(len(tabs) > 1, path)
            self.assertEqual([t["key"] for t in tabs if t["current"]], [], path)

        # Rendered profile page for another player highlights NO tab
        self.client.force_login(self.viewer)
        profile_html = self.client.get(reverse("game_profile", args=[self.other.id])).content.decode()
        self._assert_no_game_tab_active(profile_html)

        # Rendered expertise page for another player highlights NO tab
        other_exp_html = self.client.get(reverse("game_player_expertise", args=[self.other.id])).content.decode()
        self._assert_no_game_tab_active(other_exp_html)

        # Rendered staff performance report for another player highlights NO tab
        self.client.force_login(self.staff)
        staff_report_html = self.client.get(reverse("game_player_report", args=[self.other.id])).content.decode()
        self._assert_no_game_tab_active(staff_report_html)

        # Own /game/me/ report still highlights Statistics tab
        own_report_html = self.client.get(reverse("game_report")).content.decode()
        idx = own_report_html.index('data-testid="tab-game-statistics"')
        tag = own_report_html[own_report_html.rfind("<a", 0, idx):own_report_html.index(">", idx) + 1]
        self.assertIn("tab-segment-active", tag)
        self.assertIn('aria-current="page"', tag)

    def test_collapsible_expertise_on_statistics_and_profile_and_redirect(self):
        self.client.force_login(self.viewer)

        # Direct /game/expertise/ redirects to Statistics #expertise
        redir = self.client.get(reverse("game_expertise"))
        self.assertRedirects(redir, f"{reverse('game_leaderboard')}#expertise", fetch_redirect_response=False)

        # Statistics has closed-by-default collapsible Expertise section with lazy panel URL and no Expertise tab
        stats_html = self.client.get(reverse("game_leaderboard")).content.decode()
        self.assertNotIn('data-testid="tab-game-expertise"', stats_html)
        stats_body = stats_html[stats_html.index('<div id="game-board"'):]
        self.assertIn('data-testid="stats-expertise-details"', stats_body)
        idx = stats_body.index('data-testid="stats-expertise-details"')
        tag = stats_body[stats_body.rfind("<details", 0, idx):stats_body.index(">", idx) + 1]
        self.assertNotIn(" open", tag)
        self.assertIn(f'data-expertise-url="{reverse("game_expertise")}?panel=1"', tag)
        self.assertIn("game_expertise_lazy.js", stats_html)

        # Lazy panel endpoint renders embeddable expertise tree HTML
        panel_resp = self.client.get(f"{reverse('game_expertise')}?panel=1")
        self.assertEqual(panel_resp.status_code, 200)
        panel_html = panel_resp.content.decode()
        self.assertIn('data-testid="expertise-panel"', panel_html)
        self.assertIn('data-testid="expertise-root"', panel_html)
        self.assertNotIn("<html", panel_html)

        # Other player's profile also has closed-by-default collapsible Expertise section
        prof_html = self.client.get(reverse("game_profile", args=[self.other.id])).content.decode()
        prof_body = prof_html[prof_html.index('<div id="game-profile"'):]
        self.assertIn('data-testid="profile-expertise-details"', prof_body)
        pidx = prof_body.index('data-testid="profile-expertise-details"')
        ptag = prof_body[prof_body.rfind("<details", 0, pidx):prof_body.index(">", pidx) + 1]
        self.assertNotIn(" open", ptag)
        self.assertIn(f'data-expertise-url="{reverse("game_player_expertise", args=[self.other.id])}?panel=1"', ptag)

        other_panel = self.client.get(f"{reverse('game_player_expertise', args=[self.other.id])}?panel=1")
        self.assertEqual(other_panel.status_code, 200)
        self.assertIn('data-testid="expertise-panel"', other_panel.content.decode())

        # Revoking GAME_EXPERTISE hides the collapsible Expertise section and blocks ?panel=1
        access_switches.set_person(self.viewer, {areas.GAME_EXPERTISE: access_switches.TAKEN}, self.staff, access_switches.ACCOUNT)
        self.client.force_login(self.viewer.__class__.objects.get(pk=self.viewer.pk))
        revoked_html = self.client.get(reverse("game_leaderboard")).content.decode()
        self.assertNotIn('data-testid="stats-expertise-details"', revoked_html[revoked_html.index('<div id="game-board"'):])
        self.assertEqual(self.client.get(f"{reverse('game_expertise')}?panel=1").status_code, 403)

    def test_statistics_and_profile_render_without_nested_box_borders(self):
        from html.parser import HTMLParser

        class BoxDepth(HTMLParser):
            SKIP = frozenset({
                "input", "select", "textarea", "button", "br", "hr", "img", "meta",
                "link", "source", "path", "circle", "rect", "line", "polygon", "use", "option",
            })

            def __init__(self):
                super().__init__()
                self.stack = []
                self.nested = []

            def handle_starttag(self, tag, attrs):
                if tag in self.SKIP:
                    return
                cls = dict(attrs).get("class", "")
                is_box = "border" in cls.split()
                self.stack.append((tag, is_box, self.getpos()[0]))
                if is_box and sum(1 for _, b, _ in self.stack if b) >= 2:
                    self.nested.append((tag, self.getpos()[0], cls))

            def handle_endtag(self, tag):
                for i in range(len(self.stack) - 1, -1, -1):
                    if self.stack[i][0] == tag:
                        del self.stack[i:]
                        break

        self.client.force_login(self.viewer)
        for url, marker in (
            (reverse("game_leaderboard"), '<div id="game-board"'),
            (reverse("game_profile", args=[self.other.id]), '<div id="game-profile"'),
        ):
            with self.subTest(url=url):
                html = self.client.get(url).content.decode()
                body = html[html.index(marker):html.index("</main>")]
                parser = BoxDepth()
                parser.feed(body)
                nested_containers = [n for n in parser.nested if n[0] in ("div", "section", "details", "ol", "ul")]
                self.assertEqual(nested_containers, [], f"Nested box borders on {url}: {nested_containers}")

    def test_modified_profile_templates_contain_no_prose_dashes(self):
        for rel in (
            "beetles/game_profile.html",
            "beetles/game_leaderboard.html",
            "beetles/game_report.html",
            "beetles/includes/game_expertise_panel.html",
            "beetles/includes/game_accuracy.html",
            "beetles/includes/game_mode_summaries.html",
            "beetles/includes/game_losses.html",
            "beetles/includes/game_retroactive_summary.html",
        ):
            text = (TEMPLATES_DIR / rel).read_text(encoding="utf-8")
            self.assertEqual(_find_prose_dash_lines(text), [], f"Prose dash found in {rel}")

