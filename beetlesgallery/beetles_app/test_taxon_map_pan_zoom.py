"""
Interactive zoom and drag (pan) for the world distribution map (includes/taxon_map.html):
  - Crisp SVG viewBox zooming (1x to 8x) and clamped dragging on species & higher-taxon pages and panels.
  - Compact neutral-grey top-right zoom controls (+, -, reset) with accessible labels and disabled states at 1x.
  - CSS scale-compensated strokes (--kg-map-scale), touch-action switching (pan-y at 1x, none when zoomed),
    and grab/grabbing cursors.
  - Idempotent JS binding across initial page load, Taxonomy Browser dynamic panel loads, and DOM mutations.
"""
from html.parser import HTMLParser
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase
from django.urls import reverse

from beetlesgallery.beetles_app.test_knowledge import KnowledgeCase, evidence, small_release

REPO_ROOT = Path(settings.BASE_DIR)
STATIC = REPO_ROOT / "beetlesgallery" / "static"
TEMPLATES = REPO_ROOT / "beetlesgallery" / "templates"


class _MapParser(HTMLParser):
    """Collect elements inside <figure class="kg-map" data-testid="map">."""

    def __init__(self):
        super().__init__()
        self.in_map = False
        self.depth = 0
        self.viewport = None
        self.controls = None
        self.svg = None
        self.buttons = []
        self.uses = []
        self.figcaption_text = []
        self._in_figcaption = False
        self._current_btn = None

    def handle_starttag(self, tag, attrs):
        attr_map = dict(attrs)
        if not self.in_map and tag == "figure" and attr_map.get("data-testid") == "map":
            self.in_map = True
            self.depth = 1
            return
        if not self.in_map:
            return
        self.depth += 1
        if tag == "div" and "data-map-viewport" in attr_map:
            self.viewport = attr_map
        elif tag == "div" and attr_map.get("data-testid") == "map-controls":
            self.controls = attr_map
        elif tag == "svg" and self.svg is None:
            self.svg = attr_map
        elif tag == "button":
            btn = {"attrs": attr_map, "icons": []}
            self.buttons.append(btn)
            self._current_btn = btn
        elif tag == "i" and self._current_btn is not None:
            self._current_btn["icons"].append(attr_map)
        elif tag == "use":
            self.uses.append(attr_map)
        elif tag == "figcaption":
            self._in_figcaption = True

    def handle_data(self, data):
        if self.in_map and self._in_figcaption:
            self.figcaption_text.append(data)

    def handle_endtag(self, tag):
        if not self.in_map:
            return
        if tag == "button":
            self._current_btn = None
        elif tag == "figcaption":
            self._in_figcaption = False
        self.depth -= 1
        if self.depth == 0:
            self.in_map = False


def _parse_map(html):
    parser = _MapParser()
    parser.feed(html)
    return parser


class TaxonMapPanZoomTemplateTests(KnowledgeCase):
    """Rendered map markup across standalone species/group pages and Taxonomy Browser panels."""

    def setUp(self):
        super().setUp()
        tables = small_release()
        for sp in tables["species"]:
            sp["subfamily"] = "Scolytinae"
        tables["higher_taxa"].extend([
            {"node_id": "tribe:Testini", "name": "Testini", "size_min_mm": "1", "size_median_mm": "2", "size_max_mm": "3"},
            {"node_id": "subfamily:Scolytinae", "name": "Scolytinae", "size_min_mm": "1", "size_median_mm": "2", "size_max_mm": "3"},
        ])
        tables["evidence"].append(evidence("f4"))
        self.load(tables)

    def _assert_controls_markup(self, parsed):
        self.assertIsNotNone(parsed.viewport)
        self.assertIn("kg-map-viewport", parsed.viewport.get("class", ""))
        self.assertEqual(parsed.viewport.get("tabindex"), "0")

        self.assertIsNotNone(parsed.controls)
        self.assertEqual(parsed.controls.get("role"), "group")
        self.assertEqual(parsed.controls.get("aria-label"), "Map zoom controls")

        self.assertIsNotNone(parsed.svg)
        self.assertEqual(parsed.svg.get("viewbox"), "0 0 1000 453")
        self.assertEqual(parsed.svg.get("role"), "img")

        by_zoom = {btn["attrs"].get("data-map-zoom"): btn for btn in parsed.buttons}
        self.assertEqual(set(by_zoom), {"in", "out", "reset"})

        expected = {
            "in": ("Zoom in", False, "fi-rr-plus"),
            "out": ("Zoom out", True, "fi-rr-minus"),
            "reset": ("Reset map view", True, "fi-rr-refresh"),
        }
        for action, (label, is_disabled, icon_class) in expected.items():
            btn = by_zoom[action]
            attrs = btn["attrs"]
            self.assertEqual(attrs.get("type"), "button")
            self.assertEqual(attrs.get("aria-label"), label)
            self.assertNotIn("text-gray-400", attrs.get("class", ""))
            self.assertEqual("disabled" in attrs, is_disabled)
            self.assertEqual(len(btn["icons"]), 1)
            icon_cls = btn["icons"][0].get("class", "")
            self.assertIn(icon_class, icon_cls)
            self.assertEqual(btn["icons"][0].get("aria-hidden"), "true")
            self.assertNotIn("mt-", icon_cls)

    def test_species_page_and_panel_render_pan_zoom_map_with_clickable_countries(self):
        self.assertRedirects(
            self.client.get(reverse("species_page", args=["T-1"])),
            f"{reverse('taxonomy_browser')}?species=T-1",
            fetch_redirect_response=False,
        )
        resp = self.page("T-1", panel="1")
        self.assertEqual(resp.status_code, 200)
        parsed = _parse_map(resp.content.decode("utf-8"))
        self._assert_controls_markup(parsed)
        fact_uses = [u for u in parsed.uses if u.get("data-fact") == "f4"]
        self.assertEqual(len(fact_uses), 1)
        self.assertIn("world.svg#MX", fact_uses[0].get("href", ""))
        self.assertIn("Recorded", "".join(parsed.figcaption_text))

    def test_group_page_and_panel_render_pan_zoom_map_with_species_legend(self):
        for rank, name in (("genus", "Testus"), ("tribe", "Testini"), ("subfamily", "Scolytinae")):
            for query in ({}, {"panel": "1"}):
                with self.subTest(rank=rank, query=query):
                    resp = self.client.get(reverse("group_page", args=[rank, name]), query)
                    self.assertEqual(resp.status_code, 200)
                    parsed = _parse_map(resp.content.decode("utf-8"))
                    self._assert_controls_markup(parsed)
                    self.assertIn("Darker: more species", "".join(parsed.figcaption_text))
                    mx_uses = [u for u in parsed.uses if "world.svg#MX" in u.get("href", "")]
                    self.assertEqual(len(mx_uses), 1)
                    load_url = mx_uses[0].get("data-kg-load", "")
                    self.assertIn(f"/taxonomy/{rank}/{name}/shared/", load_url)
                    self.assertIn("kind=places", load_url)
                    self.assertIn("level=country", load_url)
                    self.assertIn("code=MX", load_url)
                    popup = self.client.get(load_url)
                    self.assertEqual(popup.status_code, 200)
                    popup_html = popup.content.decode("utf-8")
                    self.assertIn('data-testid="sharing"', popup_html)
                    self.assertIn("Mexico", popup_html)
                    self.assertIn('data-testid="sharing-sources"', popup_html)
                    self.assertIn('data-fact="f4"', popup_html)
                    self.assertIn("Testus unus", popup_html)

    def test_species_map_recovers_live_fact_id_when_stored_glance_fact_is_missing(self):
        from beetlesgallery.beetles_app.knowledge_models import KnowledgeTaxon

        kt = KnowledgeTaxon.objects.get(pk="species:T-1")
        kt.glance["countries"]["MX"][0] = ""
        kt.save()

        resp = self.page("T-1", panel=1)
        self.assertEqual(resp.status_code, 200)
        parsed = _parse_map(resp.content.decode("utf-8"))
        fact_uses = [u for u in parsed.uses if "world.svg#MX" in u.get("href", "")]
        self.assertEqual(len(fact_uses), 1)
        self.assertEqual(fact_uses[0].get("data-fact"), "f4")

    def test_taxon_map_template_has_no_prose_dashes_or_text_gray_400_buttons(self):
        src = (TEMPLATES / "beetles" / "includes" / "taxon_map.html").read_text(encoding="utf-8")
        for forbidden in ("\u2014", "&mdash;", "\u2013", "&ndash;", " - ", "text-gray-400"):
            self.assertNotIn(forbidden, src)


class TaxonMapPanZoomAssetsTests(SimpleTestCase):
    """Static CSS and JS guardrails for viewBox pan/zoom, crisp strokes, and dynamic init."""

    def test_css_defines_viewport_controls_scale_strokes_and_keeps_existing_rules(self):
        css = (STATIC / "css" / "taxon_facts.css").read_text(encoding="utf-8")
        for expected in (
            ".kg-map { margin: 0.25rem 0 0.9rem; max-width: 38rem; }",
            ".kg-map-viewport {",
            "touch-action: pan-y;",
            "--kg-map-scale: 1;",
            '.kg-map-viewport[data-zoomed="1"] { cursor: grab; touch-action: none; }',
            '.kg-map-viewport[data-dragging="1"] { cursor: grabbing; }',
            '.kg-map [data-fact] { cursor: pointer; }',
            '.kg-map [data-kg-load] { cursor: pointer; }',
            '.kg-map-viewport[data-dragging="1"] [data-fact] { cursor: grabbing; }',
            '.kg-map-viewport[data-dragging="1"] [data-kg-load] { cursor: grabbing; }',
            "stroke-width: calc(0.6px / var(--kg-map-scale, 1));",
            "stroke-width: calc(1.2px / var(--kg-map-scale, 1));",
            ".kg-map-controls {",
            ".kg-map-btn {",
            ".kg-map-btn:disabled { opacity: 0.4; cursor: default; }",
            ".kg-section-info-btn {",
        ):
            self.assertIn(expected, css)

    def test_js_wires_idempotent_pan_zoom_across_initial_and_dynamic_panel_loads(self):
        js = (STATIC / "js" / "taxon_facts.js").read_text(encoding="utf-8")
        for expected in (
            "var MAP_BASE_W = 1000;",
            "var MAP_BASE_H = 453;",
            "var MAP_MAX_ZOOM = 8;",
            "var MAP_DRAG_THRESHOLD = 4;",
            'viewport.dataset.mapPanZoomBound === "1"',
            'viewport.style.setProperty("--kg-map-scale"',
            'viewport.setAttribute("data-zoomed", "1")',
            'viewport.setAttribute("data-dragging", "1")',
            "if (!isZoomed() && dy > 0) return;",
            "{ passive: false }",
            "function pinchMapStep(",
            "window.initTaxonMaps = initTaxonMaps;",
            "initTaxonMaps(document);",
            "initTaxonMaps(element);",
            'el.closest("#fact-dialog, .kg-glance, .kg-map")',
            'fact.getAttribute("data-fact")',
            'form.getAttribute("data-kg-load")',
            "function isCountryTarget(",
            'e.pointerType === "touch" ? 8 : MAP_DRAG_THRESHOLD',
        ):
            self.assertIn(expected, js)
        self.assertNotIn("MutationObserver", js)

        # Ensure the new map controller block never uses innerHTML or em/en dashes
        start = js.index("// Interactive SVG viewBox zoom and drag (pan)")
        end = js.index("// Intercept AJAX forms inside #fact-dialog")
        map_block = js[start:end]
        self.assertNotIn("innerHTML", map_block)
        for forbidden in ("\u2014", "\u2013"):
            self.assertNotIn(forbidden, map_block)
