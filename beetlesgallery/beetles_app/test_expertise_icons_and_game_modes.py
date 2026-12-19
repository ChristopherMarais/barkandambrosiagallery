"""
Tests for expertise tree icon standardization and the "Game modes" label rename:
1. All three expertise markers (.tree-dot circle, .tree-tri soft-cornered triangle,
   .tree-lit rounded square) share the same crisp offset dark-green Expert border
   (#15803d fill, 1.5px #14532d outer border, 1px gap), with no glowing aura or
   @keyframes expert-glow, and a soft-cornered rounded equilateral triangle.
2. "Game mix" is renamed to "Game modes" across the game UI (picker header,
   apply button, checkbox aria-labels, and JS error/dynamic labels).
"""
import re
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.core.cache import cache
from django.test import SimpleTestCase
from django.urls import reverse

from beetlesgallery.beetles_app import morph_game, orient_game
from beetlesgallery.beetles_app.models import (
    GamePreference,
    KnowledgeEvidence,
    KnowledgeFact,
    KnowledgeSource,
)
from beetlesgallery.beetles_app.test_game import GameCase

REPO_ROOT = Path(settings.BASE_DIR)
TEMPLATES_DIR = REPO_ROOT / "beetlesgallery" / "templates"
STATIC_JS_DIR = REPO_ROOT / "beetlesgallery" / "static" / "js"
EXPERTISE_TEMPLATE = TEMPLATES_DIR / "beetles" / "game_expertise.html"
PICKER_TEMPLATE = TEMPLATES_DIR / "beetles" / "includes" / "game_mode_picker.html"
PICKER_JS = STATIC_JS_DIR / "game_mode_picker.js"


def _parse_style_rules(template_path):
    html = template_path.read_text(encoding="utf-8")
    style = re.search(r"<style>(.*?)</style>", html, re.S).group(1)
    style_no_comments = re.sub(r"/\*.*?\*/", "", style, flags=re.S)
    rules = {
        selector.strip(): body.strip()
        for selector, body in re.findall(r"([^{}]+)\{([^{}]*)\}", style_no_comments)
    }
    return style_no_comments, rules


class ExpertiseIconStandardizationTests(SimpleTestCase):
    def setUp(self):
        self.style, self.rules = _parse_style_rules(EXPERTISE_TEMPLATE)

    def test_circle_and_square_expert_markers_share_exact_border_with_no_glow(self):
        dot = self.rules[".tree-dot.mark-expert"]
        lit = self.rules[".tree-lit.mark-expert"]
        self.assertEqual(dot, lit)
        self.assertIn("background: #15803d", dot)
        self.assertIn("outline: 1.5px solid #14532d", dot)
        self.assertIn("outline-offset: 1px", dot)
        self.assertNotIn("box-shadow", dot)
        self.assertNotIn("animation", dot)
        self.assertNotIn("expert-glow", self.style)
        self.assertNotIn("@keyframes", self.style)

    def test_triangle_uses_soft_rounded_corners_instead_of_sharp_clip_path(self):
        self.assertNotIn("clip-path", self.style)
        tri = self.rules[".tree-tri"]
        self.assertIn("position: relative", tri)
        tri_before = self.rules[".tree-tri::before"]
        self.assertIn("data:image/svg+xml", tri_before)
        self.assertIn("A1.50 1.50", tri_before)
        self.assertIn("var(--tri-fill", tri_before)

    def test_triangle_covers_all_scale_shades_unknown_outline_and_expert_border(self):
        expected_fills = {
            ".tree-tri.mark-shape": "#6b7280",
            ".tree-tri.mark-fair": "#ef4444",
            ".tree-tri.mark-decent": "#f97316",
            ".tree-tri.mark-good": "#facc15",
            ".tree-tri.mark-great": "#22c55e",
            ".tree-tri.mark-expert": "#15803d",
        }
        for selector, hex_color in expected_fills.items():
            with self.subTest(selector=selector):
                self.assertIn(f"--tri-fill: {hex_color}", self.rules[selector])

        tri_unknown = self.rules[".tree-tri.mark-unknown::before"]
        self.assertIn("fill='%23fff'", tri_unknown)
        self.assertIn("stroke='%239ca3af'", tri_unknown)
        self.assertIn("stroke-width='2'", tri_unknown)
        self.assertIn("stroke-linejoin='round'", tri_unknown)
        self.assertIn("mask: none", tri_unknown)

        tri_expert_border = self.rules[".tree-tri.mark-expert::after"]
        self.assertIn("fill='none'", tri_expert_border)
        self.assertIn("stroke='%2314532d'", tri_expert_border)
        self.assertIn("stroke-width='1.5'", tri_expert_border)
        self.assertIn("stroke-linejoin='round'", tri_expert_border)
        self.assertIn("inset: -0.1875rem", tri_expert_border)

    def test_legend_expert_pill_has_clearance_for_all_three_expert_borders(self):
        html = EXPERTISE_TEMPLATE.read_text(encoding="utf-8")
        m = re.search(r'<span class="([^"]+)" data-testid="legend-expert">', html)
        self.assertIsNotNone(m)
        classes = m.group(1).split()
        self.assertIn("gap-2", classes)
        self.assertIn("py-1", classes)


class ExpertiseRenderedPageTests(GameCase):
    def test_expertise_page_renders_standardized_icon_css_and_markers(self):
        self.client.force_login(self.user)
        resp = self.client.get(f"{reverse('game_expertise')}?panel=1")
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode("utf-8")
        self.assertNotIn("expert-glow", html)
        self.assertNotIn("clip-path", html)
        self.assertIn(".tree-dot.mark-expert { background: #15803d; outline: 1.5px solid #14532d; outline-offset: 1px; }", html)
        self.assertIn(".tree-lit.mark-expert { background: #15803d; outline: 1.5px solid #14532d; outline-offset: 1px; }", html)
        self.assertIn(".tree-tri.mark-expert::after", html)
        self.assertIn('data-testid="legend-expert"><span class="tree-dot mark-expert"></span>'
                      '<span class="tree-tri mark-expert"></span><span class="tree-lit mark-expert"></span>Expert</span>', html)


class GameModesLabelTests(SimpleTestCase):
    def test_no_game_mix_copy_remains_in_templates_or_static_js(self):
        hits = []
        for path in sorted(TEMPLATES_DIR.rglob("*.html")):
            text = path.read_text(encoding="utf-8")
            if re.search(r"game\s+mix", text, re.IGNORECASE):
                hits.append(path.relative_to(REPO_ROOT).as_posix())
        for path in sorted(STATIC_JS_DIR.rglob("*.js")):
            if path.name.endswith(".min.js"):
                continue
            text = path.read_text(encoding="utf-8")
            if re.search(r"game\s+mix", text, re.IGNORECASE):
                hits.append(path.relative_to(REPO_ROOT).as_posix())
        self.assertEqual(hits, [])

    def test_mode_picker_template_and_js_use_game_modes_wording(self):
        tpl = PICKER_TEMPLATE.read_text(encoding="utf-8")
        self.assertIn('<span class="gmp-menu-title">Game modes</span>', tpl)
        self.assertIn('aria-label="Include {{ m.name }} in game modes"', tpl)
        self.assertIn('data-testid="gmp-apply">Apply</button>', tpl)
        self.assertNotIn("Game mix", tpl)
        self.assertNotIn("Apply mix", tpl)
        self.assertNotIn("in mix", tpl)

        js = PICKER_JS.read_text(encoding="utf-8")
        self.assertIn("Could not update game modes.", js)
        self.assertIn("in game modes", js)
        self.assertNotIn("game mix", js.lower())
        self.assertNotIn("in mix", js)


class GameModesRenderedShellsTests(GameCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        orient_game.clear_cache()
        self.client.force_login(self.user)

    def test_all_four_game_shells_render_game_modes_heading_and_apply_button(self):
        GamePreference.objects.update_or_create(player=self.user, defaults={"granted_perks": ["all"]})
        src = KnowledgeSource.objects.create(
            source_id="src:modes-label-test",
            kind="paper",
            citation="Synthetic Modes Test Study (2026)",
            url="https://example.org/paper/modes",
        )
        fact = KnowledgeFact.objects.create(
            fact_id="f:modes-1",
            subject=f"species:{self.t_affinis.valid_species_id}",
            section="hosts",
            predicate="has_host",
            target="gbif:host-modes",
            label="Pinus sylvestris",
            in_release=True,
        )
        KnowledgeEvidence.objects.create(
            fact=fact, source=src, supports=True, url="https://example.org/paper/modes",
        )
        cache.clear()

        urls = [
            reverse("game_play", args=["mixed"]),
            reverse("orient_game"),
            reverse("morph_game"),
            reverse("fact_game"),
        ]
        with mock.patch.object(orient_game, "available", return_value=True), \
                mock.patch.object(morph_game, "available", return_value=True):
            for url in urls:
                with self.subTest(url=url):
                    resp = self.client.get(url)
                    self.assertEqual(resp.status_code, 200)
                    html = resp.content.decode("utf-8")
                    self.assertIn('<span class="gmp-menu-title">Game modes</span>', html)
                    self.assertIn('data-testid="gmp-apply">Apply</button>', html)
                    self.assertIn("in game modes", html)
                    self.assertNotIn("Game mix", html)
                    self.assertNotIn("Apply mix", html)
