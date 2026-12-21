"""Regression tests for site-wide mobile responsiveness and touch usability."""
from django.conf import settings
from django.test import SimpleTestCase

TEMPLATES = settings.BASE_DIR / "beetlesgallery" / "templates"
STATIC = settings.BASE_DIR / "beetlesgallery" / "static"


def read_template(*parts):
    return TEMPLATES.joinpath(*parts).read_text(encoding="utf-8")


def read_static(*parts):
    return STATIC.joinpath(*parts).read_text(encoding="utf-8")


class MobileShellAndNavTests(SimpleTestCase):
    def test_base_shell_mobile_viewport_zoom_guard_and_drawer(self):
        base = read_template("base.html")
        self.assertIn("viewport-fit=cover", base)
        self.assertIn("input:not([type])", base)
        self.assertIn('input[type="date"]', base)
        self.assertIn("scroll-padding-top: 4.5rem;", base)
        self.assertIn('id="mobile-menu-backdrop"', base)
        self.assertIn("z-index: 40;", base)

    def test_access_tables_use_table_scroll_wrappers(self):
        access = read_template("accounts", "access.html")
        for testid in (
            "who-table",
            "access-log",
            "assignment-audit-table",
            "image-assignments-table",
            "taxon-assignments-table",
        ):
            self.assertIn(f'data-testid="{testid}"', access)
        self.assertGreaterEqual(access.count('<div class="table-scroll'), 5)

    def test_my_account_modals_scroll_within_dynamic_viewport(self):
        account = read_template("accounts", "my_account.html")
        self.assertGreaterEqual(account.count("max-h-[90dvh]"), 3)
        self.assertNotIn("bg-black", account)


class MobileImagesAndToolsTests(SimpleTestCase):
    def test_tool_classify_handles_touch_hit_testing_and_scrollable_terms_modal(self):
        page = read_template("beetles", "tool_classify.html")
        self.assertIn("function hitTestDetection(clientX, clientY)", page)
        self.assertIn("#termsModal > div", page)
        self.assertIn("overflow-y-auto", page)

    def test_tool_annotate_supports_multitouch_pinch_and_pan(self):
        page = read_template("beetles", "tool_annotate.html")
        self.assertIn("pinchPanState", page)
        self.assertIn("activeCanvasPointers", page)

    def test_detail_photo_viewer_uses_dynamic_viewport_height(self):
        detail = read_template("beetles", "detail.html")
        self.assertIn("height: 100dvh;", detail)


class MobileTaxonomyKeyAndPathogensTests(SimpleTestCase):
    def test_taxonomy_browser_mobile_overlay_and_back_navigation(self):
        page = read_template("beetles", "taxonomy_browser.html")
        self.assertIn("z-index: auto;", page)
        self.assertIn("taxSpeciesPushed", page)
        self.assertIn(".mobile-species-open #mobile-species-bar { display: flex; }", page)

    def test_taxonomy_key_mobile_jump_pill_and_slider_drag_guard(self):
        html = read_template("beetles", "taxonomy_key.html")
        js = read_static("js", "taxonomy_key.js")
        self.assertIn('id="tk-jump-candidates"', html)
        self.assertIn("function beginSliderDrag()", js)
        self.assertIn("function endSliderDrag()", js)

    def test_interactions_preview_wraps_tabulator_footer_for_narrow_screens(self):
        page = read_template("beetles", "interactions_preview.html")
        self.assertIn(".tabulator .tabulator-footer .tabulator-paginator", page)
        self.assertIn("paginationButtonCount: window.innerWidth < 640 ? 3 : 5", page)


class MobileGameTests(SimpleTestCase):
    def test_game_profile_wraps_long_unbroken_usernames(self):
        page = read_template("beetles", "game_profile.html")
        self.assertIn("#game-profile .profile-username { overflow-wrap: anywhere; }", page)
        self.assertIn('class="profile-username min-w-0 max-w-full"', page)

    def test_game_unlocks_fact_focus_select_fits_narrow_viewports(self):
        page = read_template("beetles", "game_unlocks.html")
        self.assertIn('id="fact-focus"', page)
        self.assertIn("w-full max-w-full", page)

    def test_game_play_touch_scroll_and_lightbox_rules(self):
        morph_css = read_static("css", "morph_game.css")
        orient_css = read_static("css", "orient_game.css")
        tax_css = read_static("css", "game_taxonomy.css")
        self.assertIn("touch-action: pan-y;", morph_css)
        self.assertIn(".mg-photo-viewport.is-pinching { touch-action: none; }", morph_css)
        self.assertIn(".og-photo-frame--result.is-veil-off .og-result-overlay", orient_css)
        self.assertIn("flex: 1 1 8rem;", tax_css)

    def test_landing_home_and_expertise_narrow_phone_guards(self):
        landing = read_template("landing.html")
        home = read_template("beetles", "game_home.html")
        panel = read_template("beetles", "includes", "game_expertise_panel.html")
        self.assertIn(".home-stat-value { letter-spacing: 0.02em; }", landing)
        self.assertIn("sm:whitespace-nowrap", home)
        self.assertIn(".game-expertise-panel #tree { padding-left: 0.5rem; }", panel)
