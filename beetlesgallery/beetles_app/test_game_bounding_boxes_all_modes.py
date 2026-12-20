"""
Regression tests verifying:
1. Bounding boxes are rendered consistently across ALL photo-bearing game modes
   (Classic Naming/Similarity/Odd One Out/Find Them All, Standalone & Mixed Aspect,
   Morphology Map, Morphology Picker, Lightboxes, and History Round Review).
2. Unvalidated open Classic answers (including Similarity) report "Submitted for review"
   instead of "In review".
"""
import re
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

from beetlesgallery.beetles_app.test_game import AFFINIS
from beetlesgallery.beetles_app.test_game_answer_review import ReviewCase

BASE = Path(settings.BASE_DIR) / "beetlesgallery"
TEMPLATES = BASE / "templates" / "beetles"
STATIC_CSS = BASE / "static" / "css"
STATIC_JS = BASE / "static" / "js"
PROSE_DASH_RE = re.compile(r"\u2014|\u2013|&mdash;|&ndash;| - ")


class GameBoundingBoxesStaticTests(SimpleTestCase):
    """Static checks for shared ROI crop bounding boxes across Aspect, Morphology, Mixed, and History."""

    def test_shared_crop_box_css_uses_exact_one_sixth_to_five_sixths_pad_geometry(self):
        css = (STATIC_CSS / "game_taxonomy.css").read_text(encoding="utf-8")
        self.assertIn(".game-crop-box {", css)
        self.assertIn("left: 16.6667%;", css)
        self.assertIn("top: 16.6667%;", css)
        self.assertIn("width: 66.6667%;", css)
        self.assertIn("height: 66.6667%;", css)
        self.assertIn("pointer-events: none;", css)
        self.assertIn(".game-crop-box--compact {", css)

    def test_aspect_standalone_and_mixed_render_crop_and_lightbox_bounding_boxes(self):
        og_q = (TEMPLATES / "includes" / "orient_game_question.html").read_text(encoding="utf-8")
        og_r = (TEMPLATES / "includes" / "orient_game_result.html").read_text(encoding="utf-8")
        og_shell = (TEMPLATES / "orient_game.html").read_text(encoding="utf-8")
        og_css = (STATIC_CSS / "orient_game.css").read_text(encoding="utf-8")
        og_js = (STATIC_JS / "orient_game.js").read_text(encoding="utf-8")
        play_html = (TEMPLATES / "game_play.html").read_text(encoding="utf-8")

        for tmpl in (og_q, og_r):
            self.assertIn('class="og-photo-canvas" data-og-canvas', tmpl)
            self.assertIn('class="game-crop-box" data-testid="game-crop-box"', tmpl)

        self.assertIn('id="og-lightbox-canvas" class="og-lightbox-canvas" data-og-lb-canvas', og_shell)
        self.assertIn('class="game-crop-box" data-testid="og-lightbox-box"', og_shell)
        self.assertIn(".og-photo-canvas {", og_css)
        self.assertIn(".og-lightbox-canvas {", og_css)
        self.assertIn("function syncCanvasAspect(", og_js)
        self.assertIn("makeZoomable(lightboxFrame, lightboxCanvas || lightboxImg, lightboxReset, null)", og_js)
        self.assertIn('st.querySelector("[data-og-canvas]")', og_js)

        # Mixed Aspect keeps crop cut flag and displays #lightbox-box at exact [1/6, 1/6, 4/6, 4/6]
        self.assertIn("const cropBox = [1 / 6, 1 / 6, 4 / 6, 4 / 6];", play_html)
        self.assertIn("box: cropBox,", play_html)
        self.assertIn("cut: Boolean(im.isOrient)", play_html)

    def test_morphology_map_picker_and_lightbox_render_bounding_boxes_below_pins(self):
        mg_q = (TEMPLATES / "includes" / "morph_game_question.html").read_text(encoding="utf-8")
        mg_r = (TEMPLATES / "includes" / "morph_game_result.html").read_text(encoding="utf-8")
        mg_dlg = (TEMPLATES / "includes" / "morph_game_dialogs.html").read_text(encoding="utf-8")
        mg_css = (STATIC_CSS / "morph_game.css").read_text(encoding="utf-8")

        # Both Morphology Map and Morphology Picker cards include .game-crop-box
        self.assertGreaterEqual(mg_q.count('data-testid="game-crop-box"'), 2)
        self.assertGreaterEqual(mg_r.count('data-testid="game-crop-box"'), 2)
        # Morphology Picker question wraps image in shrink-wrapped .mg-match-canvas matching Result tiles
        self.assertIn('class="mg-photo-canvas mg-match-canvas"', mg_q)
        self.assertIn('class="game-crop-box" data-testid="mg-lightbox-box"', mg_dlg)
        # Pin overlays stay above the crop bounding box and not-visible dimming still matches nested imgs
        self.assertIn(".mg-pin-overlay { position: absolute; inset: 0; z-index: 2;", mg_css)
        self.assertIn(".mg-match-tile.is-not-visible .mg-match-frame img {", mg_css)

    def test_history_round_review_renders_bounding_boxes_across_classic_aspect_and_morphology(self):
        rr = (TEMPLATES / "game_round_review.html").read_text(encoding="utf-8")
        self.assertIn('cropBox.className = "game-crop-box game-crop-box--compact";', rr)
        self.assertIn('lbBox.style.left = "16.6667%"; lbBox.style.top = "16.6667%";', rr)
        self.assertIn('ctx.strokeStyle = "rgba(17,24,39,.7)";', rr)
        self.assertIn(".rv-pin-overlay { position: absolute; inset: 0; z-index: 2;", rr)
        self.assertIn(".rv-mp-canvas {", rr)

    def test_zero_prose_dashes_in_updated_crop_box_templates_and_css(self):
        comment_re = re.compile(r"\{#.*?#\}|\{%\s*comment\s*%\}.*?\{%\s*endcomment\s*%\}|/\*.*?\*/", re.DOTALL)
        for path in (
            STATIC_CSS / "game_taxonomy.css",
            TEMPLATES / "includes" / "orient_game_question.html",
            TEMPLATES / "includes" / "orient_game_result.html",
            TEMPLATES / "includes" / "morph_game_question.html",
            TEMPLATES / "includes" / "morph_game_result.html",
            TEMPLATES / "includes" / "morph_game_dialogs.html",
        ):
            cleaned = comment_re.sub("", path.read_text(encoding="utf-8"))
            with self.subTest(path=path.name):
                self.assertIsNone(PROSE_DASH_RE.search(cleaned))


class SimilaritySubmittedForReviewHeadlineTests(ReviewCase):
    """Verify open Similarity answers report 'Submitted for review' instead of 'In review'."""

    def test_similarity_open_answer_headline_says_submitted_for_review(self):
        open_one, partner = self.roi(self.t_affinis, validated=False), self.roi(self.t_ferr)
        review = self.answer(
            {"a": str(open_one.id), "b": str(partner.id), "check": False, "mode": "pair"},
            {"pair_answer": "genus"},
        )
        self.assertEqual(review["points"]["basis"], "agreement")
        self.assertEqual(review["headline"], "Submitted for review")

        # Naming open answer also uses the same standardized wording
        cls_rev = self.classify(self.roi(validated=False), AFFINIS)
        self.assertEqual(cls_rev["headline"], "Submitted for review")

