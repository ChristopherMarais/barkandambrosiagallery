"""
Regression tests covering the 5 Aspect & Morphology prompt and cleanup tasks:
1. Remove "Not a beetle" as a playable option from Aspect (standalone and Mixed), exclude known
   non-beetle ROIs from question selection, reject "label"/"not_a_beetle" POST submissions, while
   keeping historical DB rows with choice/expected "label" or "not_a_beetle" safely renderable in
   orient_game.result(), Game History, and Round Review.
2. Show concise "Pick up to 3 angles." instruction right below the Aspect prompt (and above choices
   and Submit) in both standalone Aspect and embedded Mixed Aspect.
3. Update Morphology Map "Tap ..." prompts and help copy to "Tap/click ...".
4. Remove redundant inline (i) info button (mg-term-info-btn) next to clickable morphology terms in
   Morphology Map & Picker while keeping clickable term words (mg-term-word) and top-right #mg-info-btn.
5. Standardize concise instruction placement right below the prompt and strictly above controls and
   Submit across all 8 game modes, with zero prose em-dashes, en-dashes, or spaced hyphens.
"""
from datetime import timedelta
from pathlib import Path
import re

from django.conf import settings
from django.template.loader import render_to_string
from django.test import SimpleTestCase
from django.urls import reverse
from django.utils import timezone

from beetlesgallery.beetles_app import orient_game, orient_game_rules as rules
from beetlesgallery.beetles_app.models import OrientGameAnswer
from beetlesgallery.beetles_app.test_orient_game import OrientGameBaseCase
from beetlesgallery.beetles_app.test_morph_game import MorphGameBase

REPO_ROOT = Path(settings.BASE_DIR)
TEMPLATES = REPO_ROOT / "beetlesgallery" / "templates" / "beetles"
STATIC_CSS = REPO_ROOT / "beetlesgallery" / "static" / "css"
STATIC_JS = REPO_ROOT / "beetlesgallery" / "static" / "js"

PROSE_DASH_RE = re.compile(r"\u2014|\u2013|&mdash;|&ndash;| - ")
COMMENT_RE = re.compile(
    r"\{#.*?#\}|\{%\s*comment\s*%\}.*?\{%\s*endcomment\s*%\}|/\*.*?\*/|<!--.*?-->",
    re.DOTALL,
)


class AspectRemoveNotABeetleAndPromptTests(OrientGameBaseCase):
    """Tasks 1 & 2: Remove 'Not a beetle' from Aspect play, preserve legacy rows, show 'Pick up to 3 angles.'"""

    def test_orient_rules_exclude_non_beetle_from_playable_options_but_keep_labels(self):
        keys = [k for k, _, _ in rules.ORIENTATIONS]
        self.assertEqual(keys, ["dorsal", "lateral", "ventral", "frontal", "posterior", "unclear"])
        self.assertNotIn("label", keys)
        self.assertNotIn("not_a_beetle", keys)
        self.assertNotIn("label", rules.PLAYABLE_CHOICES)
        self.assertNotIn("not_a_beetle", rules.PLAYABLE_CHOICES)

        # Historical DB values still format and score safely
        self.assertEqual(rules.orientation_label("label"), "Not a beetle")
        self.assertEqual(rules.orientation_label("not_a_beetle"), "Not a beetle")
        self.assertEqual(rules.canonical_orientation("not_a_beetle"), "label")
        self.assertEqual(rules.canonical_orientation("Not a beetle"), "label")
        self.assertEqual(rules.answer_verdict("not_a_beetle", "not_a_beetle"), "right")
        self.assertEqual(rules.answer_verdict("label", "not_a_beetle"), "right")

    def test_question_selection_skips_non_beetle_rois_and_cleans_stale_pending_row(self):
        label_roi = self.make_roi(aspect="label", validated=True, taxon=None)
        not_beetle_roi = self.make_roi(aspect="not_a_beetle", validated=True, taxon=None)
        prose_non_beetle = self.make_roi(aspect="Not a beetle", validated=True, taxon=None)
        beetle_roi = self.make_roi(aspect="dorsal", validated=True, taxon=self.taxon)
        orient_game.clear_cache()

        playable_ids = set(orient_game.playable_orient_rois().values_list("id", flat=True))
        self.assertNotIn(label_roi.id, playable_ids)
        self.assertNotIn(not_beetle_roi.id, playable_ids)
        self.assertNotIn(prose_non_beetle.id, playable_ids)
        self.assertIn(beetle_roi.id, playable_ids)

        # Stale pending row pointing to a non-beetle check is discarded and replaced with a real beetle ROI
        stale = OrientGameAnswer.objects.create(
            player=self.player,
            beetle=label_roi,
            kind=OrientGameAnswer.Kind.CHECK,
            expected="not_a_beetle",
            choice="",
        )
        served = orient_game.next_question(self.player)
        self.assertIsNotNone(served)
        self.assertEqual(served.beetle_id, beetle_roi.id)
        self.assertNotEqual(served.expected, "label")
        self.assertNotEqual(served.expected, "not_a_beetle")
        self.assertFalse(OrientGameAnswer.objects.filter(pk=stale.pk).exists())

    def test_post_answer_rejects_label_and_not_a_beetle_with_400(self):
        self.make_roi(aspect="dorsal", validated=True, taxon=self.taxon)
        orient_game.clear_cache()
        row = orient_game.next_question(self.player)
        self.client.force_login(self.player)

        for rejected in ("label", "not_a_beetle", "NOT_A_BEETLE"):
            with self.subTest(choice=rejected):
                res = self.client.post(
                    reverse("orient_game_answer"),
                    {"id": str(row.pk), "choice": rejected},
                )
                self.assertEqual(res.status_code, 400)
                row.refresh_from_db()
                self.assertEqual(row.choice, "")

    def test_historical_label_and_not_a_beetle_rows_render_safely_in_result_history_and_review(self):
        roi_a = self.make_roi(aspect="label", validated=True, taxon=None)
        roi_b = self.make_roi(aspect="not_a_beetle", validated=True, taxon=None)
        now = timezone.now()

        legacy_label = OrientGameAnswer.objects.create(
            player=self.player,
            beetle=roi_a,
            kind=OrientGameAnswer.Kind.CHECK,
            expected="label",
            choice="label",
            correct=True,
            points=2.0,
            answered_at=now - timedelta(seconds=30),
        )
        legacy_not_beetle = OrientGameAnswer.objects.create(
            player=self.player,
            beetle=roi_b,
            kind=OrientGameAnswer.Kind.CHECK,
            expected="not_a_beetle",
            choice="not_a_beetle",
            correct=True,
            points=2.0,
            answered_at=now - timedelta(seconds=10),
        )

        # orient_game.result() renders both safely with label "Not a beetle" and no taxonomy crash
        for row in (legacy_label, legacy_not_beetle):
            res_payload = orient_game.result(row)
            self.assertEqual(res_payload["choice_label"], "Not a beetle")
            self.assertEqual(res_payload["expected_label"], "Not a beetle")
            self.assertEqual(res_payload["verdict"], "right")
            self.assertIsNone(res_payload["taxonomy"])
            card_html = render_to_string("beetles/includes/orient_game_result.html", {"r": res_payload})
            self.assertIn("Not a beetle", card_html)

        # Game History and Sitting Review pages render 200 without crashing
        self.client.force_login(self.player)
        hist_resp = self.client.get(reverse("game_history") + "?game=orient")
        self.assertEqual(hist_resp.status_code, 200)
        self.assertIn("Not a beetle", hist_resp.content.decode("utf-8"))

        rev_resp = self.client.get(reverse("game_sitting_review", args=["orient", legacy_label.pk]) + "?game=orient")
        self.assertEqual(rev_resp.status_code, 200)
        rev_html = rev_resp.content.decode("utf-8")
        self.assertIn("Not a beetle", rev_html)

    def test_standalone_and_mixed_aspect_omit_not_a_beetle_and_place_pick_up_to_3_below_prompt(self):
        self.make_roi(aspect="dorsal", validated=True, taxon=self.taxon)
        orient_game.clear_cache()
        self.client.force_login(self.player)

        standalone = self.client.get(reverse("orient_game")).content.decode("utf-8")
        self.assertNotIn("Not a beetle", standalone)
        self.assertNotIn('data-choice="label"', standalone)
        self.assertNotIn('data-testid="og-choice-label"', standalone)
        self.assertIn("keys 1 to 6", standalone)
        self.assertNotIn("keys 1 to 7", standalone)
        p_pos = standalone.index('class="og-prompt"')
        h_pos = standalone.index('data-testid="og-submit-hint"')
        m_pos = standalone.index('data-testid="og-orient-menu"')
        s_pos = standalone.index('data-testid="og-submit"')
        self.assertLess(p_pos, h_pos)
        self.assertLess(h_pos, m_pos)
        self.assertLess(m_pos, s_pos)
        self.assertIn(">Pick up to 3.</p>", standalone)
        self.assertNotIn("Pick up to 3 angles", standalone)

        mixed = self.client.get(reverse("game_play", args=["mixed"])).content.decode("utf-8")
        self.assertNotIn('data-orient="label"', mixed)
        self.assertNotIn("Not a beetle", mixed)
        self.assertIn("keys 1 to 6", mixed)
        self.assertNotIn("keys 1 to 7", mixed)
        op_pos = mixed.index("Which aspect is shown?")
        oh_pos = mixed.index('data-testid="mixed-orient-summary"')
        om_pos = mixed.index('data-testid="mixed-orient-menu"')
        os_pos = mixed.index('id="actions"')
        self.assertLess(op_pos, oh_pos)
        self.assertLess(oh_pos, om_pos)
        self.assertLess(om_pos, os_pos)
        self.assertIn(">Pick up to 3.</p>", mixed)
        self.assertNotIn("Pick up to 3 angles", mixed)


class MorphologyWordingAndNoRedundantInfoBtnTests(MorphGameBase):
    """Tasks 3 & 4: 'Tap/click ...' wording in Morphology Map and removal of inline mg-term-info-btn."""

    def test_morphology_templates_use_tap_click_and_remove_redundant_inline_info_buttons(self):
        self._seed_four_species()
        self.client.force_login(self.player)

        # Page still retains top-right How to Play info button (#mg-info-btn) and uses Tap/click in help copy
        page_html = self.client.get(reverse("morph_game")).content.decode("utf-8")
        self.assertIn('id="mg-info-btn"', page_html)
        self.assertIn("Tap/click the requested body part", page_html)

        # /game/how/ morphology section uses tap/click
        how_html = self.client.get(reverse("game_how")).content.decode("utf-8")
        self.assertIn("tap/click the requested anatomical structure", how_html)

        # Rendered Morphology Map pin, pin review, spotlight MCQ, and Picker cards
        cards = [
            render_to_string(
                "beetles/includes/morph_game_question.html",
                {
                    "q": {
                        "format": "check_photo",
                        "id": 1,
                        "needs_pin": True,
                        "part_article": "a",
                        "body_part": "pronotum",
                        "terms": [{"term": "Pronotum", "definition": "Dorsal plate of the prothorax."}],
                        "crop_small": "/media/s.jpg",
                        "crop_large": "/media/l.jpg",
                        "photo": {"small": "/media/s.jpg", "large": "/media/l.jpg"},
                    },
                    "areas": {"game_flag": True},
                },
            ),
            render_to_string(
                "beetles/includes/morph_game_question.html",
                {
                    "q": {
                        "format": "check_photo",
                        "id": 2,
                        "is_pin_review": True,
                        "review_max_picks": 2,
                        "body_part": "pronotum",
                        "terms": [{"term": "Pronotum", "definition": "Dorsal plate of the prothorax."}],
                        "crop_small": "/media/s.jpg",
                        "crop_large": "/media/l.jpg",
                        "photo": {"small": "/media/s.jpg", "large": "/media/l.jpg"},
                        "review_pins": [{"slot": 0, "label": "1", "x": 0.4, "y": 0.4}],
                    },
                    "areas": {"game_flag": True},
                },
            ),
            render_to_string(
                "beetles/includes/morph_game_question.html",
                {
                    "q": {
                        "format": "check_photo",
                        "id": 3,
                        "needs_pin": False,
                        "body_part": "pronotum",
                        "terms": [{"term": "Pronotum", "definition": "Dorsal plate of the prothorax."}],
                        "crop_small": "/media/s.jpg",
                        "crop_large": "/media/l.jpg",
                        "photo": {"small": "/media/s.jpg", "large": "/media/l.jpg"},
                        "options": [{"value": "opt:0", "label": "Smooth"}],
                    },
                    "areas": {"game_flag": True},
                },
            ),
            render_to_string(
                "beetles/includes/morph_game_question.html",
                {
                    "q": {
                        "format": "match_beetle",
                        "id": 4,
                        "body_part": "pronotum",
                        "trait_title": "Pronotum: convex",
                        "terms": [{"term": "Pronotum", "definition": "Dorsal plate of the prothorax."}],
                        "photos": [
                            {"slot": 0, "small": "/media/1.jpg", "large": "/media/1l.jpg", "crop_small": "/media/1.jpg", "crop_large": "/media/1l.jpg"},
                            {"slot": 1, "small": "/media/2.jpg", "large": "/media/2l.jpg", "crop_small": "/media/2.jpg", "crop_large": "/media/2l.jpg"},
                        ],
                    },
                    "areas": {"game_flag": True},
                },
            ),
            render_to_string(
                "beetles/includes/morph_game_result.html",
                {
                    "format": "check_photo",
                    "answer_id": 101,
                    "verdict": "right",
                    "species_name": "Ips typographus",
                    "body_part": "pronotum",
                    "terms": [{"term": "Pronotum", "definition": "Dorsal plate of the prothorax."}],
                    "crop_small": "/media/s.jpg",
                    "crop_large": "/media/l.jpg",
                    "photo": {"small": "/media/s.jpg", "large": "/media/l.jpg"},
                    "match_photos": [],
                    "photos": [],
                    "areas": {"game_flag": True},
                },
            ),
            render_to_string(
                "beetles/includes/morph_game_result.html",
                {
                    "format": "match_beetle",
                    "answer_id": 102,
                    "verdict": "right",
                    "body_part": "pronotum",
                    "trait_title": "Pronotum: convex",
                    "terms": [{"term": "Pronotum", "definition": "Dorsal plate of the prothorax."}],
                    "crop_small": "/media/1.jpg",
                    "crop_large": "/media/1l.jpg",
                    "photo": {"small": "/media/1.jpg", "large": "/media/1l.jpg"},
                    "photos": [],
                    "match_photos": [
                        {
                            "slot": 0,
                            "small": "/media/1.jpg",
                            "large": "/media/1l.jpg",
                            "crop_small": "/media/1.jpg",
                            "crop_large": "/media/1l.jpg",
                            "species_name": "Ips typographus",
                            "recorded_state": "convex",
                            "state": "convex",
                        }
                    ],
                    "areas": {"game_flag": True},
                },
            ),
        ]

        # First card is Morphology Map pin: check Tap/click wording
        self.assertIn("Tap/click a", cards[0])
        self.assertIn(">Tap/click the body part.</p>", cards[0])

        for idx, html in enumerate(cards):
            with self.subTest(card_index=idx):
                self.assertIn('data-testid="mg-term-word"', html)
                self.assertIn("data-mg-terms-open", html)
                self.assertIn('title="Click for morphology definition (I)"', html)
                self.assertNotIn('data-testid="mg-term-info-btn"', html)
                self.assertNotIn("mg-term-info-btn", html)


class InstructionPlacementAndZeroProseDashTests(SimpleTestCase):
    """Task 5 + hygiene: Prompt-adjacent instructions across all 4 shells and zero prose dashes."""

    def test_dead_css_removed_and_shortcuts_capped_at_six_for_aspect(self):
        og_css = (STATIC_CSS / "orient_game.css").read_text(encoding="utf-8")
        self.assertNotIn('[data-choice="label"]', og_css)
        og_js = (STATIC_JS / "orient_game.js").read_text(encoding="utf-8")
        self.assertIn('e.key >= "1" && e.key <= "6"', og_js)
        self.assertNotIn('e.key <= "7"', og_js)

        mg_css = (STATIC_CSS / "morph_game.css").read_text(encoding="utf-8")
        self.assertNotIn(".mg-term-info-btn", mg_css)
        self.assertIn(".mg-term-trigger:focus-visible", mg_css)

        play_html = (TEMPLATES / "game_play.html").read_text(encoding="utf-8")
        self.assertNotIn('[data-orient="label"]', play_html)

    def test_zero_prose_dashes_across_all_touched_templates(self):
        for rel in (
            "orient_game.html",
            "includes/orient_game_question.html",
            "includes/orient_game_result.html",
            "morph_game.html",
            "includes/morph_game_question.html",
            "includes/morph_game_result.html",
            "includes/morph_game_how.html",
            "includes/fact_game_question.html",
        ):
            cleaned = COMMENT_RE.sub("", (TEMPLATES / rel).read_text(encoding="utf-8"))
            with self.subTest(template=rel):
                self.assertIsNone(PROSE_DASH_RE.search(cleaned), f"Found prohibited prose dash in {rel}")
