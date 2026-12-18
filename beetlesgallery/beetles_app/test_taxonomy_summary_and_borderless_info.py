"""Regression tests for:
1. Taxonomy Browser summary section heading ("Summary", replacing "At a glance").
2. Borderless `(i)` info buttons site-wide while keeping non-info header buttons boxed.
"""
from html.parser import HTMLParser
from pathlib import Path
import re

from django.conf import settings
from django.test import SimpleTestCase
from django.urls import reverse

from beetlesgallery.beetles_app.test_knowledge import KnowledgeCase, small_release
from beetlesgallery.beetles_app.testing import PageBehaviourCase

ROOT = Path(settings.BASE_DIR) / "beetlesgallery"
TEMPLATES = ROOT / "templates"
STATIC = ROOT / "static"
CSS = STATIC / "css"


class _TagCollector(HTMLParser):
    """Collect opening tag attributes by id or data-testid."""

    def __init__(self):
        super().__init__()
        self.by_id = {}
        self.by_testid = {}

    def handle_starttag(self, tag, attrs):
        attr_map = dict(attrs)
        attr_map["_tag"] = tag
        if "id" in attr_map:
            self.by_id[attr_map["id"]] = attr_map
        if "data-testid" in attr_map:
            self.by_testid.setdefault(attr_map["data-testid"], []).append(attr_map)


def _collect_tags(html):
    parser = _TagCollector()
    parser.feed(html)
    return parser


def _css_block(css_text, selector):
    pattern = re.compile(r"^[ \t]*" + re.escape(selector) + r"\s*\{([^}]*)\}", re.MULTILINE)
    match = pattern.search(css_text)
    return match.group(1) if match else ""


class TaxonomySummaryHeadingTests(KnowledgeCase):
    """Species and higher-taxon panels label the opening collapsible 'Summary', never 'At a glance'."""

    def setUp(self):
        super().setUp()
        self.load(small_release())

    def test_species_and_group_panels_render_summary_not_at_a_glance(self):
        species_panel = self.client.get(reverse("species_page", args=["T-1"]), {"panel": "1"}).content.decode()
        self.assertIn('data-testid="glance-collapsible"', species_panel)
        self.assertIn('<span class="kg-collapsible-title">Summary</span>', species_panel)
        self.assertNotIn("At a glance", species_panel)

        group_panel = self.client.get(reverse("group_page", args=["genus", "Testus"]), {"panel": "1"}).content.decode()
        self.assertIn('data-testid="glance-collapsible"', group_panel)
        self.assertIn('<span class="kg-collapsible-title">Summary</span>', group_panel)
        self.assertNotIn("At a glance", group_panel)

    def test_no_user_facing_at_a_glance_remains_in_templates_or_js(self):
        for path in sorted(TEMPLATES.rglob("*.html")):
            text = path.read_text(encoding="utf-8")
            # Strip Django template comments before checking visible copy
            stripped = re.sub(r"\{%\s*comment\s*%\}.*?\{%\s*endcomment\s*%\}", "", text, flags=re.S)
            stripped = re.sub(r"\{#.*?#\}", "", stripped, flags=re.S)
            stripped = re.sub(r"<!--.*?-->", "", stripped, flags=re.S)
            with self.subTest(template=path.relative_to(TEMPLATES).as_posix()):
                self.assertNotIn("at a glance", stripped.lower())


class BorderlessInfoButtonsCssTests(SimpleTestCase):
    """Every clickable (i) info button across the site is borderless at rest; non-info buttons keep boxes."""

    def test_shared_btn_info_icon_is_borderless_in_source_and_built_css(self):
        src = (CSS / "input.css").read_text(encoding="utf-8")
        built = (CSS / "style.css").read_text(encoding="utf-8")

        src_rule = _css_block(src, ".btn-info-icon")
        self.assertTrue(src_rule)
        self.assertIn("bg-transparent", src_rule)
        self.assertIn("rounded-full", src_rule)
        self.assertIn("border: 0;", src_rule)
        self.assertIn("box-shadow: none;", src_rule)
        self.assertNotIn("bg-white", src_rule)
        self.assertNotIn("border-gray-300", src_rule)
        self.assertNotIn("shadow-xs", src_rule)

        # In built style.css, .btn-info-icon uses nested &:hover, so inspect up to .btn-info-icon i
        start = built.index(".btn-info-icon {")
        end = built.index(".btn-info-icon i {", start)
        built_rule = built[start:end]
        self.assertIn("background-color: transparent;", built_rule)
        self.assertIn("border: 0;", built_rule)
        self.assertIn("box-shadow: none;", built_rule)
        self.assertNotIn("border-width: 1px;", built_rule)

    def test_component_info_buttons_are_borderless_across_stylesheets(self):
        cases = [
            ("taxon_facts.css", ".kg-section-info-btn"),
            ("taxonomy_key.css", ".tk-glossary-btn"),
            ("morph_game.css", ".mg-term-info-btn"),
        ]
        for filename, selector in cases:
            with self.subTest(file=filename, selector=selector):
                css = (CSS / filename).read_text(encoding="utf-8")
                rule = _css_block(css, selector)
                self.assertTrue(rule, f"Missing {selector} in {filename}")
                self.assertIn("border: 0;", rule)
                self.assertIn("background: transparent;", rule)
                self.assertIn("box-shadow: none;", rule)
                self.assertIn("border-radius: 9999px;", rule)
                self.assertNotIn("border: 1px solid", rule)

        game_play = (TEMPLATES / "beetles" / "game_play.html").read_text(encoding="utf-8")
        open_help_rule = _css_block(game_play, "#open-help")
        self.assertIn("border: 0;", open_help_rule)
        self.assertIn("background: transparent;", open_help_rule)
        self.assertIn("box-shadow: none;", open_help_rule)
        self.assertIn("border-radius: 9999px;", open_help_rule)

    def test_templates_use_borderless_info_button_and_keep_non_info_buttons_boxed(self):
        info_inc = (TEMPLATES / "beetles" / "includes" / "info_button.html").read_text(encoding="utf-8")
        self.assertIn('class="btn-info-icon hit-area"', info_inc)
        self.assertNotIn("btn-secondary", info_inc)

        shortcuts = _collect_tags(
            (TEMPLATES / "beetles" / "includes" / "game_shortcuts_button.html").read_text(encoding="utf-8")
        )
        shortcuts_cls = set(shortcuts.by_id["game-shortcuts-btn"].get("class", "").split())
        self.assertIn("btn-secondary", shortcuts_cls)
        self.assertNotIn("btn-info-icon", shortcuts_cls)

        for rel, btn_id in (
            ("beetles/fact_game.html", "fg-history-btn"),
            ("beetles/morph_game.html", "mg-history-btn"),
        ):
            with self.subTest(template=rel, btn_id=btn_id):
                tags = _collect_tags((TEMPLATES / rel).read_text(encoding="utf-8"))
                cls = set(tags.by_id[btn_id].get("class", "").split())
                self.assertIn("btn-secondary", cls)
                self.assertNotIn("btn-info-icon", cls)


class BorderlessInfoButtonsRenderedTests(PageBehaviourCase):
    """Rendered pages expose borderless btn-info-icon triggers with hit-area and no btn-secondary box."""

    def test_taxonomy_browser_and_game_home_use_shared_borderless_info_button(self):
        self.client.force_login(self.superuser)

        for url_name, btn_id in (
            ("taxonomy_browser", "taxonomy-info-btn"),
            ("game_home", "game-info-btn"),
            ("ai_key", "tk-info-btn"),
            ("beetles_image_browser", "browser-info-btn"),
            ("tool_classify", "classify-info-btn"),
        ):
            with self.subTest(url=url_name, btn_id=btn_id):
                html = self.client.get(reverse(url_name)).content.decode()
                tags = _collect_tags(html)
                if btn_id in tags.by_id:
                    tag = tags.by_id[btn_id]
                else:
                    self.assertIn(btn_id, tags.by_testid)
                    tag = tags.by_testid[btn_id][0]
                cls = set(tag.get("class", "").split())
                self.assertIn("btn-info-icon", cls)
                self.assertIn("hit-area", cls)
                self.assertNotIn("btn-secondary", cls)
