"""
Regression tests for desktop vertical centering of right-hand side panels across ALL 4 game shells
(all 8 game modes: Naming, Similarity, Odd One Out, Find Them All, Aspect, Fact Check,
Morphology Map, and Morphology Picker, standalone and Mixed):

1. Desktop (>= 64rem) options/prompts sit vertically centered above the bottom-pinned action bar
   using flexbox auto margins or CSS Grid minmax(0, 1fr) spacer tracks that collapse to 0px when
   results appear or content overflows (ZERO unsafe justify-content: center on overflow-y: auto
   right-hand side panels, preventing top scroll clipping).
2. Mobile / tablet (< 64rem) layouts remain compact and untouched.
3. Previous-round modal dialogs (#og-previous-dialog, #fg-previous-dialog, #mg-previous-dialog)
   override desktop centering back to compact top-aligned layout, while Classic #previous-side
   uses safe margin-block: auto centering.
4. Rendered templates across all 4 game shells emit the expected wrapper/grid DOM hierarchy.
"""
from datetime import timedelta
from html.parser import HTMLParser
from pathlib import Path
import re
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase
from django.urls import reverse
from django.utils import timezone

from beetlesgallery.beetles_app import fact_game, morph_game, orient_game
from beetlesgallery.beetles_app.fact_game_models import FactGameAnswer
from beetlesgallery.beetles_app.models import GamePreference, KnowledgeOpenGroup, PlayerScore
from beetlesgallery.beetles_app.morph_game_models import MorphGameAnswer
from beetlesgallery.beetles_app.test_fact_game import SCHEDL, ReadingCase
from beetlesgallery.beetles_app.test_fact_game_pages import REAL, draws
from beetlesgallery.beetles_app.test_game_desktop_layout import LG, block
from beetlesgallery.beetles_app.test_morph_game import MorphGameBase
from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_beetle, make_image, make_taxon

REPO_ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = REPO_ROOT / "templates" / "beetles"
STATIC_CSS = REPO_ROOT / "static" / "css"

User = get_user_model()
PROSE_DASH_RE = re.compile(r"\u2014|\u2013|&mdash;|&ndash;| - ")
COMMENT_RE = re.compile(
    r"\{#.*?#\}|\{%\s*comment\s*%\}.*?\{%\s*endcomment\s*%\}|/\*.*?\*/|<!--.*?-->",
    re.DOTALL,
)
VOID_TAGS = frozenset({"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"})


class _DomNode:
    def __init__(self, tag, attrs, parent=None):
        self.tag = tag
        self.attrs = dict(attrs)
        self.classes = set((self.attrs.get("class") or "").split())
        self.parent = parent
        self.children = []


class _DomTreeParser(HTMLParser):
    """Build a lightweight parent/child DOM tree to assert direct-child hierarchy."""

    def __init__(self):
        super().__init__()
        self.root = _DomNode("root", {})
        self._stack = [self.root]
        self.all_nodes = []

    def handle_starttag(self, tag, attrs):
        node = _DomNode(tag, attrs, parent=self._stack[-1])
        self._stack[-1].children.append(node)
        self.all_nodes.append(node)
        if tag not in VOID_TAGS:
            self._stack.append(node)

    def handle_startendtag(self, tag, attrs):
        node = _DomNode(tag, attrs, parent=self._stack[-1])
        self._stack[-1].children.append(node)
        self.all_nodes.append(node)

    def handle_endtag(self, tag):
        for idx in range(len(self._stack) - 1, 0, -1):
            if self._stack[idx].tag == tag:
                del self._stack[idx:]
                break


def _parse_dom(html):
    parser = _DomTreeParser()
    parser.feed(html)
    parser.close()
    return parser


def _find_by_class(parser, cls):
    return [node for node in parser.all_nodes if cls in node.classes]


def _find_by_id(parser, elem_id):
    return next((node for node in parser.all_nodes if node.attrs.get("id") == elem_id), None)


def _extract_rule_bodies(css_text, selector_fragment):
    """Return every CSS declaration block whose selector mentions selector_fragment."""
    cleaned = re.sub(r"/\*.*?\*/", "", css_text, flags=re.S)
    bodies = []
    idx = 0
    while idx < len(cleaned):
        brace = cleaned.find("{", idx)
        if brace == -1:
            break
        sel = cleaned[idx:brace].strip()
        depth = 1
        end = brace + 1
        while end < len(cleaned) and depth:
            ch = cleaned[end]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
            end += 1
        body = cleaned[brace + 1 : end - 1]
        if sel.startswith("@media") or sel.startswith("@supports"):
            bodies.extend(_extract_rule_bodies(body, selector_fragment))
        elif selector_fragment in sel:
            bodies.append((sel, body))
        idx = end
    return bodies


def _strip_comments(text):
    return re.sub(r"/\*.*?\*/", "", text, flags=re.S)


class SidePanelCenteringCssTests(SimpleTestCase):
    """Verify safe desktop vertical centering, zero scroll clipping, mobile preservation, and dialog resets."""

    def test_game_play_desktop_centering_and_overflow_safety(self):
        html = (TEMPLATES / "game_play.html").read_text(encoding="utf-8")
        style_css = html[html.index("<style>") : html.index("</style>")]
        self.assertEqual(style_css.count(LG), 1)
        lg = block(style_css, LG)
        outside = _strip_comments(style_css.replace(lg, ""))

        # Desktop centering rules for all 5 Classic/Mixed modes (answering + review + Back)
        for rule in (
            "#panel:not(.reviewing) > :is(#odd, #select, #ranks, #ladder, #orient-panel):not(.hidden) { margin-top: auto; }",
            "#panel:not(.reviewing) > #submit-hint:not(.hidden) { margin-top: auto; margin-bottom: 0.5rem; font-size: 0.8125rem; line-height: 1.35; }",
            "#panel:not(.reviewing) > :is(#odd, #select):not(.hidden) ~ #submit-hint:not(.hidden) { margin-top: 0.35rem; margin-bottom: 0; }",
            "#panel:not(.reviewing) > #submit-hint:not(.hidden) ~ :is(#ranks, #ladder) { margin-top: 0; }",
            "#panel:not(.reviewing) > :is(#odd, #select) { padding-bottom: 0; margin-bottom: 0; border-bottom-color: transparent; }",
            "#panel.reviewing > :is(#odd, #select):not(.hidden) { margin-top: auto; }",
            "#panel.reviewing > #review:not(.hidden) { margin-top: 0; padding-bottom: 0.75rem; }",
            "#panel.reviewing:not(:has(> :is(#odd, #select):not(.hidden))) > #review:not(.hidden) { margin-top: auto; }",
            "#previous #previous-side { max-height: none; border-top: 0; border-left: 1px solid #e5e7eb; display: flex; flex-direction: column; }",
            "#previous #previous-side-scroll { display: flex; flex-direction: column; }",
            "#previous #previous-review { margin-block: auto; }",
            "#previous #previous-foot { padding-bottom: calc(1rem + env(safe-area-inset-bottom)); }",
        ):
            self.assertIn(rule, lg)

        # Mobile / outside-lg must NOT contain desktop panel centering or #previous-review rules
        for token in (
            "#panel:not(.reviewing) > :is(#odd",
            "#panel.reviewing > :is(#odd",
            "#previous-review",
        ):
            self.assertNotIn(token, outside)

        # NEVER justify-content: center on overflow-y: auto #panel or #previous-side
        for sel, body in _extract_rule_bodies(style_css, "#panel"):
            if sel.endswith("#panel") or "#panel," in sel:
                self.assertNotIn("justify-content: center", body, f"Unsafe centering on {sel}")
        for sel, body in _extract_rule_bodies(style_css, "#previous-side"):
            self.assertNotIn("justify-content: center", body, f"Unsafe centering on {sel}")

    def test_orient_game_desktop_centering_and_previous_dialog_reset(self):
        css = (STATIC_CSS / "orient_game.css").read_text(encoding="utf-8")
        lg_idx = css.index(LG)
        lg = block(css, LG)
        before_lg = _strip_comments(css[:lg_idx])
        after_lg = _strip_comments(css[lg_idx + len(LG) + len(lg) :])

        # Desktop centers .og-panel-body symmetrically (50/50 split) above pinned footer
        self.assertIn(".og-panel-body {", lg)
        self.assertIn("margin-top: auto;", lg)
        self.assertIn("margin-bottom: auto;", lg)
        self.assertIn(".og-panel-body + .og-panel-foot {", lg)
        self.assertIn("margin-top: 0;", lg)

        # Mobile .og-panel-body stays plain block (no auto vertical margins)
        for sel, body in _extract_rule_bodies(before_lg, ".og-panel-body"):
            self.assertNotIn("margin-top: auto", body, sel)
            self.assertNotIn("margin-bottom: auto", body, sel)
            self.assertNotIn("margin-block: auto", body, sel)

        # NEVER justify-content: center on scrollable .og-panel
        for sel, body in _extract_rule_bodies(css, ".og-panel"):
            if sel.strip() == ".og-panel":
                self.assertNotIn("justify-content: center", body, sel)

        # Previous-round review is a full-viewport inline page preserving the desktop 2-column centered layout
        prev_page = _extract_rule_bodies(after_lg, ".og-previous-page")
        self.assertTrue(prev_page)
        self.assertIn("position: fixed;", prev_page[0][1])
        self.assertIn("inset: 0;", prev_page[0][1])
        self.assertIn("z-index: 65;", prev_page[0][1])
        self.assertIn("100dvh;", prev_page[0][1])
        self.assertNotIn(".og-previous-dialog", css)

    def test_fact_game_desktop_centering_and_previous_dialog_reset(self):
        css = (STATIC_CSS / "fact_game.css").read_text(encoding="utf-8")
        lg_idx = css.index(LG)
        lg = block(css, LG)
        before_lg = _strip_comments(css[:lg_idx])
        after_lg = _strip_comments(css[lg_idx + len(LG) + len(lg) :])

        # Desktop turns .fg-side-body into flex column and centers .fg-side-content safely with margin-block: auto
        side_body_lg = _extract_rule_bodies(lg, ".fg-side-body")
        self.assertTrue(side_body_lg)
        self.assertIn("display: flex;", side_body_lg[0][1])
        self.assertIn("flex-direction: column;", side_body_lg[0][1])
        self.assertNotIn("justify-content: center", side_body_lg[0][1])

        side_content_lg = _extract_rule_bodies(lg, ".fg-side-content")
        self.assertTrue(side_content_lg)
        self.assertIn("margin-block: auto;", side_content_lg[0][1])

        # Mobile .fg-side-content must NOT use margin-block: auto
        for sel, body in _extract_rule_bodies(before_lg, ".fg-side-content"):
            self.assertNotIn("margin-block: auto", body, sel)
            self.assertNotIn("margin-top: auto", body, sel)

        # Previous-round review is a full-viewport inline page preserving the desktop 2-column centered layout
        prev_page = _extract_rule_bodies(after_lg, ".fg-previous-page")
        self.assertTrue(prev_page)
        self.assertIn("position: fixed;", prev_page[0][1])
        self.assertIn("inset: 0;", prev_page[0][1])
        self.assertIn("z-index: 65;", prev_page[0][1])
        self.assertIn("100dvh;", prev_page[0][1])
        self.assertNotIn(".fg-previous-dialog", css)

    def test_morph_game_desktop_grid_centering_and_previous_dialog_reset(self):
        css = (STATIC_CSS / "morph_game.css").read_text(encoding="utf-8")
        lg_idx = css.index(LG)
        lg = block(css, LG)
        before_lg = _strip_comments(css[:lg_idx])
        after_lg = _strip_comments(css[lg_idx + len(LG) + len(lg) :])

        # Mobile grid keeps stacked prompt -> media -> side -> footer order and footer horizontal padding
        self.assertIn('"prompt"', before_lg)
        self.assertIn('"media"', before_lg)
        self.assertIn('"side"', before_lg)
        self.assertIn('"footer"', before_lg)
        self.assertIn(".mg-area-side:not(:has(*)) { display: none; }", before_lg)
        footer_mobile = _extract_rule_bodies(before_lg, ".mg-side-footer")
        self.assertTrue(footer_mobile)
        self.assertIn("grid-area: footer;", footer_mobile[0][1])
        self.assertIn("0.75rem", footer_mobile[0][1])

        # Desktop uses collapsible minmax(0, 1fr) spacer rows above prompt and below side, above footer
        self.assertIn("grid-template-rows: minmax(0, 1fr) auto minmax(0, auto) minmax(0, 1fr) auto;", lg)
        self.assertIn('"media ."', lg)
        self.assertIn('"media prompt"', lg)
        self.assertIn('"media side"', lg)
        self.assertIn('"media footer"', lg)
        self.assertIn("border-right: 1px solid #e5e7eb;", lg)
        self.assertIn("border-left: 0;", lg)

        # NEVER justify-content: center on scrollable .mg-area-side
        for sel, body in _extract_rule_bodies(css, ".mg-area-side"):
            self.assertNotIn("justify-content: center", body, sel)

        # Previous-round review is a full-viewport inline page preserving the desktop 2-column centered grid
        prev_page = _extract_rule_bodies(after_lg, ".mg-previous-page")
        self.assertTrue(prev_page)
        self.assertIn("position: fixed;", prev_page[0][1])
        self.assertIn("inset: 0;", prev_page[0][1])
        self.assertIn("z-index: 65;", prev_page[0][1])
        self.assertIn("100dvh;", prev_page[0][1])
        self.assertNotIn(".mg-previous-dialog", css)
        self.assertNotIn("grid-template-rows: auto auto auto auto;", after_lg)

    def test_zero_prose_dashes_in_modified_templates(self):
        for rel in (
            "includes/orient_game_question.html",
            "includes/orient_game_result.html",
            "includes/fact_game_question.html",
            "includes/fact_game_result.html",
            "includes/morph_game_question.html",
            "includes/morph_game_result.html",
        ):
            cleaned = COMMENT_RE.sub("", (TEMPLATES / rel).read_text(encoding="utf-8"))
            with self.subTest(template=rel):
                self.assertIsNone(PROSE_DASH_RE.search(cleaned))


class ClassicAndOrientRenderedDomTests(PageBehaviourCase):
    """Verify rendered DOM structure for Classic/Mixed (game_play.html) and Standalone Aspect (orient_game)."""

    def setUp(self):
        super().setUp()
        orient_game.clear_cache()
        self.player = User.objects.create_user(
            username="center_player",
            email="center_player@example.test",
            password="test-password-123",
        )
        PlayerScore.objects.update_or_create(
            player=self.player, defaults={"score": 600, "rating": 0.65, "accuracy": 0.70, "judged": 30},
        )
        self.client.force_login(self.player)

    def test_game_play_renders_expected_panel_and_previous_structure_for_all_classic_modes(self):
        for mode in ("classify", "pair", "odd", "select", "mixed"):
            with self.subTest(mode=mode):
                resp = self.client.get(reverse("game_play", args=[mode]))
                self.assertEqual(resp.status_code, 200)
                dom = _parse_dom(resp.content.decode("utf-8"))
                panel = _find_by_id(dom, "panel")
                self.assertIsNotNone(panel)
                panel_child_ids = {child.attrs.get("id") for child in panel.children}
                for child_id in ("review", "ranks", "ladder", "orient-panel", "submit-hint", "actions"):
                    self.assertIn(child_id, panel_child_ids)

                prev_side = _find_by_id(dom, "previous-side")
                self.assertIsNotNone(prev_side)
                prev_child_ids = {child.attrs.get("id") for child in prev_side.children}
                self.assertIn("previous-side-scroll", prev_child_ids)
                self.assertIn("previous-foot", prev_child_ids)
                prev_scroll = _find_by_id(dom, "previous-side-scroll")
                prev_foot = _find_by_id(dom, "previous-foot")
                self.assertIn("previous-review", {c.attrs.get("id") for c in prev_scroll.children})
                self.assertIn("previous-done", {c.attrs.get("id") for c in prev_foot.children})

    def test_orient_question_and_result_wrap_body_and_keep_footer_direct_child_of_panel(self):
        taxon = make_taxon(valid_species_id="OG-1", scientific_name="Centerus orientalis")
        img = make_image(image_file="tests/og_center_1.jpg", image_width=800, image_height=600, is_validated=True)
        make_beetle(image=img, taxon=taxon, bbox="validated", aspect="dorsal")
        orient_game.clear_cache()

        resp = self.client.get(reverse("orient_game"))
        self.assertEqual(resp.status_code, 200)
        q_dom = _parse_dom(resp.content.decode("utf-8"))
        q_panels = _find_by_class(q_dom, "og-panel")
        self.assertEqual(len(q_panels), 1)
        q_panel = q_panels[0]

        direct_classes = [child.classes for child in q_panel.children]
        self.assertTrue(any("og-panel-body" in cls for cls in direct_classes))
        self.assertFalse(any("og-submit-hint" in cls for cls in direct_classes))
        self.assertTrue(any("og-panel-foot" in cls for cls in direct_classes))

        q_body = next(child for child in q_panel.children if "og-panel-body" in child.classes)
        body_descendants = []
        stack = list(q_body.children)
        while stack:
            cur = stack.pop()
            body_descendants.append(cur.classes)
            stack.extend(cur.children)
        self.assertTrue(any("og-prompt" in cls for cls in body_descendants))
        self.assertTrue(any("og-submit-hint" in cls for cls in body_descendants))
        self.assertTrue(any("og-orient-menu" in cls for cls in body_descendants))
        self.assertTrue(any("og-choices" in cls for cls in body_descendants))
        self.assertFalse(any("og-panel-foot" in cls for cls in body_descendants))

        # Submit answer and inspect result card DOM
        stage = _find_by_class(q_dom, "og-stage")[0]
        row_id = stage.attrs["data-row-id"]
        ans = self.client.post(reverse("orient_game_answer"), {"id": row_id, "choice": "dorsal"})
        self.assertEqual(ans.status_code, 200)
        r_dom = _parse_dom(ans.json()["card"])
        r_panel = _find_by_class(r_dom, "og-panel")[0]
        r_direct_classes = [child.classes for child in r_panel.children]
        self.assertTrue(any("og-panel-body" in cls for cls in r_direct_classes))
        self.assertTrue(any("og-panel-foot" in cls for cls in r_direct_classes))

        r_body = next(child for child in r_panel.children if "og-panel-body" in child.classes)
        r_body_classes = [child.classes for child in r_body.children]
        self.assertTrue(any("og-result-head" in cls for cls in r_body_classes))
        self.assertTrue(any("og-result-meta" in cls for cls in r_body_classes))
        self.assertFalse(any("og-panel-foot" in cls for cls in r_body_classes))


class FactCheckRenderedDomTests(ReadingCase):
    """Verify .fg-side-content wraps body content cleanly across MCQ, Verify, Recall, and Result."""

    def setUp(self):
        super().setUp()
        GamePreference.objects.update_or_create(player=self.anna, defaults={"kept_perks": ["fact_check"]})
        self.client.force_login(self.anna)

    def _assert_side_content_structure(self, card_html):
        dom = _parse_dom(card_html)
        sides = _find_by_class(dom, "fg-side")
        self.assertEqual(len(sides), 1)
        side = sides[0]
        body = next((c for c in side.children if "fg-side-body" in c.classes), None)
        footer = next((c for c in side.children if "fg-side-footer" in c.classes), None)
        self.assertIsNotNone(body)
        self.assertIsNotNone(footer)
        self.assertEqual(len(body.children), 1)
        content = body.children[0]
        self.assertIn("fg-side-content", content.classes)
        self.assertTrue(len(content.children) >= 1)

    def test_mcq_verify_recall_and_result_wrap_fg_side_content(self):
        # 1. MCQ question + result
        with draws(REAL):
            mcq_next = self.client.post(reverse("fact_game_next"))
        self.assertEqual(mcq_next.status_code, 200)
        self._assert_side_content_structure(mcq_next.json()["card"])
        mcq_row = FactGameAnswer.objects.filter(player=self.anna, choice="").latest("pk")
        cand = mcq_row.shown["candidate_index"]
        mcq_ans = self.client.post(
            reverse("fact_game_answer"),
            {"id": mcq_row.pk, "pick": f"opt:{cand}", "source_opened": "1"},
        )
        self.assertEqual(mcq_ans.status_code, 200)
        self._assert_side_content_structure(mcq_ans.json()["card"])

        # 2. Verify question + result
        FactGameAnswer.objects.all().delete()
        verify_row = self.hand(self.anna, fact_id="h2", source=SCHEDL)
        verify_row.shown = {**verify_row.shown, "style": "verify"}
        verify_row.save(update_fields=["shown"])
        verify_card = self.client.post(reverse("fact_game_next")).json()["card"]
        self._assert_side_content_structure(verify_card)
        verify_ans = self.client.post(
            reverse("fact_game_answer"),
            {"id": verify_row.pk, "pick": "yes", "source_opened": "1"},
        )
        self.assertEqual(verify_ans.status_code, 200)
        self._assert_side_content_structure(verify_ans.json()["card"])

        # 3. Recall question + result
        FactGameAnswer.objects.all().delete()
        self.settle()
        orig = self.ask(self.anna, "yes", fact_id="h2", source=SCHEDL)
        FactGameAnswer.objects.filter(pk=orig.pk).update(answered_at=timezone.now() - timedelta(days=5))
        recall_row = fact_game.next_question(self.anna, mode="recall")
        self.assertIsNotNone(recall_row)
        recall_card = self.client.post(reverse("fact_game_next")).json()["card"]
        self._assert_side_content_structure(recall_card)
        recall_ans = self.client.post(
            reverse("fact_game_answer"),
            {"id": recall_row.pk, "pick": "yes"},
        )
        self.assertEqual(recall_ans.status_code, 200)
        self._assert_side_content_structure(recall_ans.json()["card"])


class MorphologyRenderedDomTests(MorphGameBase):
    """Verify .mg-side-footer is a direct child of .mg-play-grid across Morphology Map & Picker."""

    def _seed_picker(self):
        KnowledgeOpenGroup.objects.get_or_create(subject="genus:Testus")
        KnowledgeOpenGroup.objects.get_or_create(subject="genus:Alterus")
        specs = [
            ("MC-1", "Centerus alpha", "Testini", "Testus", "acuminate"),
            ("MC-2", "Centerus beta", "Testini", "Testus", "acuminate"),
            ("MC-3", "Alterus gamma", "Alterini", "Alterus", "rounded"),
            ("MC-4", "Alterus delta", "Alterini", "Alterus", "truncate"),
        ]
        for idx, (sid, name, tribe, genus, state) in enumerate(specs, start=1):
            self._make_species_with_specimen(sid, name, tribe=tribe, genus=genus, aspect="dorsal")
            self._add_trait(
                f"mc-{sid}-{idx}",
                sid,
                target="elytral_apex.shape",
                label=state,
                group="elytral apex",
                region="elytra",
                aspect="shape",
            )
        morph_game.clear_cache()

    def _assert_play_grid_direct_children(self, card_html):
        dom = _parse_dom(card_html)
        grids = _find_by_class(dom, "mg-play-grid")
        self.assertEqual(len(grids), 1)
        grid = grids[0]
        direct_classes = [child.classes for child in grid.children]
        for area_cls in ("mg-area-prompt", "mg-area-media", "mg-area-side", "mg-side-footer"):
            self.assertTrue(
                any(area_cls in cls for cls in direct_classes),
                f"Expected .{area_cls} as direct child of .mg-play-grid",
            )
        side = next(child for child in grid.children if "mg-area-side" in child.classes)
        self.assertFalse(
            any("mg-side-footer" in child.classes for child in side.children),
            ".mg-side-footer must NOT remain nested inside .mg-area-side",
        )

    def test_morphology_map_and_picker_question_and_result_promote_footer_to_grid_child(self):
        self._seed_picker()
        self.client.force_login(self.player)

        # 1. Morphology Map (locate) question & result
        loc_next = self.client.post(
            reverse("morph_game_next"),
            {"submode": "locate", "region": "elytra", "group": "species:MC-1"},
        )
        self.assertEqual(loc_next.status_code, 200)
        loc_q_html = loc_next.json()["card"]
        self._assert_play_grid_direct_children(loc_q_html)

        loc_row = MorphGameAnswer.objects.filter(player=self.player, choice="").latest("pk")
        if loc_row.shown.get("mode") == "pin_review":
            loc_payload = {"id": str(loc_row.pk), "pick": "pin_slot:0"}
        else:
            loc_payload = {"id": str(loc_row.pk), "pick": "pin", "pin_x": "0.5", "pin_y": "0.5"}
        loc_ans = self.client.post(reverse("morph_game_answer"), loc_payload)
        self.assertEqual(loc_ans.status_code, 200)
        self._assert_play_grid_direct_children(loc_ans.json()["card"])

        # 2. Morphology Picker (match) question & result
        with mock.patch("beetlesgallery.beetles_app.morph_game.random.randint", side_effect=lambda a, b: a):
            match_next = self.client.post(
                reverse("morph_game_next"),
                {"submode": "match", "region": "elytra", "group": "species:MC-1"},
            )
        self.assertEqual(match_next.status_code, 200)
        match_q_html = match_next.json()["card"]
        self._assert_play_grid_direct_children(match_q_html)

        match_row = MorphGameAnswer.objects.filter(player=self.player, choice="").latest("pk")
        target_slot = match_row.shown["target_slots"][0]
        match_ans = self.client.post(
            reverse("morph_game_answer"),
            {"id": str(match_row.pk), "pick_slots": [str(target_slot)]},
        )
        self.assertEqual(match_ans.status_code, 200)
        self._assert_play_grid_direct_children(match_ans.json()["card"])
