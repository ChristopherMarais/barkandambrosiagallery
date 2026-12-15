"""
Tests for consistent responsive section tab placement (including the Image annotation page)
and the sliding selection indicator (page_tabs.js + input.css/style.css).
"""
from pathlib import Path

from django.test import SimpleTestCase
from django.urls import reverse

from beetlesgallery.beetles_app.testing import PageBehaviourCase

ROOT = Path(__file__).resolve().parents[2]
TEMPLATES = ROOT / "beetlesgallery" / "templates"
STATIC = ROOT / "beetlesgallery" / "static"


class SlidingTabsAssetsTests(SimpleTestCase):
    def test_base_loads_page_tabs_script_and_places_section_tabs_bar_above_main(self):
        base = (TEMPLATES / "base.html").read_text(encoding="utf-8")
        self.assertIn("js/page_tabs.js", base)
        self.assertIn('data-testid="section-tabs-bar"', base)
        self.assertLess(base.index('data-testid="section-tabs-bar"'), base.index("<main "))

    def test_tool_annotate_uses_the_shared_section_tabs_position(self):
        annotate = (TEMPLATES / "beetles" / "tool_annotate.html").read_text(encoding="utf-8")
        self.assertNotIn("{% block section_tabs %}", annotate)
        self.assertNotIn("page_tabs.html", annotate)

    def test_slider_styles_are_in_input_and_built_stylesheet(self):
        input_css = (STATIC / "css" / "input.css").read_text(encoding="utf-8")
        built_css = (STATIC / "css" / "style.css").read_text(encoding="utf-8")
        for marker in (".tab-slider", ".tab-slider.is-animated", "#nav-progress", "#nav-loading-indicator",
                       ".nav-spinner", ".loading-spinner", ".loading-spinner-sm", ".loading-spinner-md",
                       "prefers-reduced-motion"):
            self.assertIn(marker, input_css)
            self.assertIn(marker, built_css)

    def test_page_tabs_script_handles_sliding_resize_bfcache_and_safe_navigation(self):
        js = (STATIC / "js" / "page_tabs.js").read_text(encoding="utf-8")
        for marker in ("tab-slider", "is-animated", "ResizeObserver", "pageshow", "prefers-reduced-motion",
                       "nav-progress", "nav-loading-indicator", "#sidenav, #mobile-menu", "setTabLoading"):
            self.assertIn(marker, js)
        # Zero artificial click delay and no hover prefetch that could trigger side-effecting GET routes
        self.assertNotIn("SLIDE_NAV_DELAY_MS", js)
        self.assertNotIn("pointerenter", js)
        self.assertNotIn('rel = "prefetch"', js)

    def test_mobile_menu_opens_without_artificial_delay_and_supports_escape(self):
        js = (STATIC / "js" / "footer_basehtml.js").read_text(encoding="utf-8")
        self.assertIn("requestAnimationFrame", js)
        self.assertIn("Escape", js)
        self.assertIn("aria-expanded", js)


class SlidingTabsPlacementTests(PageBehaviourCase):
    def test_images_section_pages_place_tabs_in_the_exact_same_bar_above_main(self):
        self.client.force_login(self.superuser)
        for url_name in ("beetles_image_browser", "tool_annotate", "bulk_validate"):
            with self.subTest(page=url_name):
                html = self.client.get(reverse(url_name)).content.decode()
                self.assertEqual(html.count('data-testid="section-tabs-bar"'), 1)
                self.assertEqual(html.count('data-testid="page-tabs"'), 1)
                self.assertEqual(html.count('data-testid="mobile-section-tabs"'), 1)
                self.assertEqual(html.count('data-testid="mobile-page-tabs"'), 1)
                self.assertNotIn('data-testid="mobile-nav-title"', html)
                self.assertLess(html.index('data-testid="section-tabs-bar"'), html.index("<main "))
                self.assertIn("min-w-full sm:min-w-0", html)

    def test_pages_with_fewer_than_two_tabs_omit_the_bar(self):
        self.client.force_login(self.user)
        html = self.client.get(reverse("beetles_image_browser")).content.decode()
        self.assertNotIn('data-testid="section-tabs-bar"', html)
        self.assertNotIn('data-testid="page-tabs"', html)
        self.assertNotIn('data-testid="mobile-section-tabs"', html)
        self.assertIn('data-testid="mobile-nav-title"', html)

