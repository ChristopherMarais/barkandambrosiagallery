"""
Tests for the Morphology game:
- Pure rules, externally visible anatomy filter, tolerance radii, Weiszfeld geometric median, consensus & scoring
- Question selection (Locate & Check + Match the Beetle), zero anti-cheat leakage, MCQ decoy & distractor isolation
- Answering, pin validation, KG mismatch flagging, post-answer flagging, and idempotency
- Geometric-median consensus settling, retroactive +8 bonus, and proven annotator follow-up
- Scientific CSV/JSON export & Taxonomy -> Data summary
- Species page interactive pins (morph_pins + lead_bbox) & morph_on navigation gating
- Crop endpoint player-ownership & access control
- Unified PlayerScore, game_rewards daily goal/streak, and strict isolation from PlayerSkill & FactGameReader
"""
import csv
import io
import json
import math
import re
from datetime import timedelta
from pathlib import Path
from unittest import mock

from PIL import Image
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import SimpleTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from beetlesgallery.beetles_app import (
    access_switches,
    areas,
    fact_game_scores,
    game_levels,
    game_rewards,
    game_scoring,
    knowledge,
    morph_game,
    morph_game_rules as rules,
    morph_game_scores as scores,
    morph_game_views,
)
from beetlesgallery.beetles_app.fact_game_models import FactGameAnswer, FactGameReader, PlayerFactSkill
from beetlesgallery.beetles_app.knowledge_models import KnowledgeFact, KnowledgeOpenGroup, KnowledgeVote
from beetlesgallery.beetles_app.models import (
    AnswerPoints,
    GameAnswer,
    GamePreference,
    GameReport,
    GameRound,
    ImageAsset,
    LabelReview,
    ModelPrediction,
    MorphGameAnswer,
    MorphGamePlayer,
    MorphPartConsensus,
    PlayerScore,
    PlayerSkill,
)
from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_beetle, make_image, make_taxon

User = get_user_model()


# ---------------------------------------------------------------------------
# Pure Rules & Consensus Math (No Database)
# ---------------------------------------------------------------------------
class MorphRulesTests(SimpleTestCase):
    def test_visible_trait_filter_accepts_external_and_rejects_internal(self):
        for reg in rules.VISIBLE_REGIONS:
            self.assertTrue(rules.is_visible_trait(reg, "pronotum", "surface", "pronotum.surface"))
        self.assertFalse(rules.is_visible_trait("internal", "gut", "lining", "gut.lining"))
        self.assertFalse(rules.is_visible_trait("genitalia", "aedeagus", "shape", "genitalia.aedeagus"))
        self.assertFalse(rules.is_visible_trait("wings", "hindwing", "venation", "wing.venation"))
        for bad in ("aedeagus", "spicule", "proventriculus", "mycangia", "spermatheca", "hindwing", "wing", "internal"):
            self.assertFalse(rules.is_visible_trait("thorax", bad, "shape", f"thorax.{bad}"), bad)
            self.assertFalse(rules.is_visible_trait("body", "body", bad, f"body.{bad}"), bad)
        self.assertTrue(rules.is_visible_trait("", "pronotum", "shape", "pronotum.shape"))
        self.assertFalse(rules.is_visible_trait("", "", "", ""))
        self.assertFalse(rules.is_visible_trait("", "unknown_organ", "shape", "unknown.shape"))

    def test_body_groups_and_region_mapping(self):
        self.assertEqual(rules.group_regions("head"), ("head", "antenna"))
        self.assertEqual(rules.group_regions("thorax"), ("thorax", "scutellum"))
        self.assertEqual(rules.group_regions("legs"), ("legs", "abdomen"))
        self.assertEqual(rules.group_regions("unknown"), ())
        self.assertEqual(rules.region_to_group("antenna"), "head")
        self.assertEqual(rules.region_to_group("scutellum"), "thorax")
        self.assertEqual(rules.region_to_group("abdomen"), "legs")

    def test_indefinite_article_handles_vowel_and_consonant_anatomy_terms(self):
        for term in (
            "elytral declivity", "elytra", "epistoma", "eye",
            "antenna", "antennal club", "abdomen", "abdominal ventrite",
        ):
            self.assertEqual(rules.indefinite_article(term), "an", term)
        for term in ("frons", "pronotum", "scutellum", "protibia", "head", "body", "legs", "uniseriate"):
            self.assertEqual(rules.indefinite_article(term), "a", term)

    def test_canonical_submode_aliases_and_mode_labels(self):
        self.assertEqual(rules.canonical_submode("locate"), "locate")
        self.assertEqual(rules.canonical_submode("CHECK_PHOTO"), "locate")
        self.assertEqual(rules.canonical_submode("match"), "match")
        self.assertEqual(rules.canonical_submode("pair"), "match")
        self.assertEqual(rules.canonical_submode("picker"), "match")
        self.assertEqual(rules.canonical_submode("match_beetle"), "match")
        self.assertEqual(rules.canonical_submode(""), "")
        self.assertEqual(rules.canonical_submode("other"), "")
        self.assertEqual(rules.MODE_LABELS[rules.CHECK_PHOTO], "Morphology Map")
        self.assertEqual(rules.MODE_LABELS[rules.MATCH_BEETLE], "Morphology Picker")

    def test_aspect_hides_part_and_compatibility_across_orientations(self):
        # Ventral hides strictly dorsal/upper-surface structures (including elytral suture, not gular/antennal sutures)
        for part, reg in (
            ("pronotum", "thorax"),
            ("pronotal disc", "thorax"),
            ("elytra", "elytra"),
            ("elytron", "elytra"),
            ("elytral declivity", "elytra"),
            ("declivity", "elytra"),
            ("scutellum", "scutellum"),
            ("interstriae", "elytra"),
            ("striae", "elytra"),
            ("dorsum", "body"),
            ("mesonotum", "thorax"),
            ("metanotum", "thorax"),
            ("humeral callus", "elytra"),
            ("elytral suture", "elytra"),
            ("suture", "elytra"),
        ):
            self.assertTrue(rules.aspect_hides_part("ventral", part, reg), f"ventral should hide {part}")
            self.assertEqual(rules.aspect_compatibility("ventral", part, reg), "hidden")
            self.assertEqual(rules.aspect_score("ventral", reg, part), -1)
        for part, reg in (
            ("prosternum", "thorax"),
            ("metaventrite", "thorax"),
            ("abdominal ventrites", "abdomen"),
            ("protibia", "legs"),
            ("gular suture", "head"),
            ("antennal club suture", "antenna"),
        ):
            self.assertFalse(rules.aspect_hides_part("ventral", part, reg), f"ventral should show {part}")

        # Dorsal hides ventral/underside and facial/mouthpart structures, without breaking word boundaries
        for part, reg in (
            ("ventrite", "abdomen"),
            ("sternite", "abdomen"),
            ("prosternum", "thorax"),
            ("mesosternum", "thorax"),
            ("metasternum", "thorax"),
            ("metaventrite", "thorax"),
            ("procoxa", "legs"),
            ("trochanter", "legs"),
            ("abdomen", "abdomen"),
            ("frons", "head"),
            ("epistoma", "head"),
            ("clypeus", "head"),
            ("mandible", "head"),
            ("labrum", "head"),
            ("maxilla", "head"),
            ("mentum", "head"),
            ("submentum", "head"),
            ("gula", "head"),
            ("mouthparts", "head"),
            ("oral cavity", "head"),
        ):
            self.assertTrue(rules.aspect_hides_part("dorsal", part, reg), f"dorsal should hide {part}")
            self.assertEqual(rules.aspect_compatibility("dorsal", part, reg), "hidden")
        for part, reg in (
            ("pronotum", "thorax"),
            ("elytra", "elytra"),
            ("elytral declivity", "elytra"),
            ("femoral tooth", "legs"),
            ("triangular pronotum", "thorax"),
            ("abdominal tergite", "abdomen"),
        ):
            self.assertFalse(rules.aspect_hides_part("dorsal", part, reg), f"dorsal should not hide {part}")

        # Posterior hides anterior/head structures
        for part, reg in (
            ("head", "head"),
            ("frons", "head"),
            ("eye", "head"),
            ("antenna", "antenna"),
            ("antennal club", "antenna"),
            ("funicle", "antenna"),
            ("scape", "antenna"),
            ("epistoma", "head"),
            ("clypeus", "head"),
            ("mandible", "head"),
            ("mouthparts", "head"),
            ("pronotal anterior margin", "thorax"),
            ("anterior margin", "thorax"),
        ):
            self.assertTrue(rules.aspect_hides_part("posterior", part, reg), f"posterior should hide {part}")
        self.assertFalse(rules.aspect_hides_part("posterior", "elytral declivity", "elytra"))
        self.assertEqual(rules.aspect_compatibility("posterior", "elytral declivity", "elytra"), "preferred")

        # Frontal hides posterior/rear/abdominal structures
        for part, reg in (
            ("elytral declivity", "elytra"),
            ("declivity", "elytra"),
            ("elytral apex", "elytra"),
            ("abdomen", "abdomen"),
            ("ventrite", "abdomen"),
            ("sternite", "abdomen"),
            ("scutellum", "scutellum"),
            ("posterior margin", "elytra"),
        ):
            self.assertTrue(rules.aspect_hides_part("frontal", part, reg), f"frontal should hide {part}")
        self.assertFalse(rules.aspect_hides_part("frontal", "frons", "head"))
        self.assertEqual(rules.aspect_compatibility("frontal", "frons", "head"), "preferred")

        # Oblique (including compound "dorso-lateral" / "3/4") shows dorsal+lateral, hides ventral underside
        for raw_oblique in ("oblique", "dorso-lateral", "3/4 view"):
            self.assertFalse(rules.aspect_hides_part(raw_oblique, "pronotum", "thorax"))
            self.assertFalse(rules.aspect_hides_part(raw_oblique, "elytral declivity", "elytra"))
            for part, reg in (
                ("prosternum", "thorax"),
                ("mesosternum", "thorax"),
                ("metasternum", "thorax"),
                ("metaventrite", "thorax"),
                ("coxa", "legs"),
                ("ventrite", "abdomen"),
                ("sternite", "abdomen"),
                ("gula", "head"),
                ("mentum", "head"),
            ):
                self.assertTrue(rules.aspect_hides_part(raw_oblique, part, reg), f"{raw_oblique} should hide {part}")

        # Lateral profile stays usable across body parts; label hides all; unknown "" is neutral fallback
        for part, reg in (("pronotum", "thorax"), ("elytral declivity", "elytra"), ("frons", "head"), ("protibia", "legs")):
            self.assertFalse(rules.aspect_hides_part("lateral", part, reg))
            self.assertTrue(rules.aspect_hides_part("label", part, reg))
            self.assertFalse(rules.aspect_hides_part("", part, reg))
            self.assertEqual(rules.aspect_compatibility("", part, reg), "unknown")
            self.assertEqual(rules.aspect_score("", reg, part), 0)
            self.assertGreater(rules.aspect_score("lateral", reg, part), rules.aspect_score("", reg, part))

    def test_parse_negated_state_and_contradicts_positive_state(self):
        # Leading negation forms + "absent" on presence
        for raw, expected in (
            ("not concave", "concave"),
            ("NOT   Convex ", "convex"),
            ("non-carinate", "carinate"),
            ("non-contiguous", "contiguous"),
            ("without spines", "spines"),
            ("lacking setae", "setae"),
            ("no carina", "carina"),
            ("absent", "present"),
        ):
            self.assertEqual(rules.parse_negated_state(raw), expected, raw)
            self.assertTrue(rules.is_negated_state(raw), raw)
        self.assertEqual(rules.parse_negated_state("absent", aspect="presence"), "present")

        # Strict word boundaries: ordinary positive words MUST NOT be misparsed as negated
        for positive in ("notched", "nodule", "nodulose", "normal", "non", "non-", "smooth", "concave", ""):
            self.assertIsNone(rules.parse_negated_state(positive), positive)
            self.assertFalse(rules.is_negated_state(positive), positive)

        # contradicts_positive_state priority and safety rules
        self.assertEqual(rules.contradicts_positive_state("concave", ["not concave"]), "explicit_negation")
        self.assertEqual(rules.contradicts_positive_state("present", ["absent"]), "explicit_negation")
        self.assertEqual(rules.contradicts_positive_state("carinate", ["non-carinate"]), "explicit_negation")
        self.assertEqual(rules.contradicts_positive_state("concave", ["not concave", "flat"]), "explicit_negation")
        self.assertEqual(rules.contradicts_positive_state("concave", ["flat"]), "contrasting_positive")
        self.assertEqual(rules.contradicts_positive_state("notched", ["smooth"]), "contrasting_positive")
        self.assertEqual(rules.contradicts_positive_state("notched", ["not notched"]), "explicit_negation")

        # Unrelated negations ("not convex" for "concave", "not concave" for "flat"/"convex") MUST be rejected
        self.assertIsNone(rules.contradicts_positive_state("concave", ["not convex"]))
        self.assertIsNone(rules.contradicts_positive_state("flat", ["not concave"]))
        self.assertIsNone(rules.contradicts_positive_state("convex", ["not concave"]))
        # Sharing the target positive state (even alongside a negation) MUST be rejected
        self.assertIsNone(rules.contradicts_positive_state("concave", ["concave", "not concave"]))
        # Negated target itself MUST be rejected
        self.assertIsNone(rules.contradicts_positive_state("not concave", ["flat"]))

        # Spotlight MCQ decoy validation
        self.assertTrue(rules.is_valid_mcq_decoy("concave", "flat"))
        self.assertTrue(rules.is_valid_mcq_decoy("concave", "not concave"))
        self.assertTrue(rules.is_valid_mcq_decoy("present", "absent"))
        self.assertFalse(rules.is_valid_mcq_decoy("concave", "concave"))
        self.assertFalse(rules.is_valid_mcq_decoy("concave", "not convex"))
        self.assertFalse(rules.is_valid_mcq_decoy("flat", "not concave"))

    def test_preferred_aspects_and_aspect_scoring(self):
        self.assertEqual(rules.preferred_aspects("head", "frons")[0], "frontal")
        self.assertEqual(rules.preferred_aspects("elytra", "elytral declivity")[0], "posterior")
        self.assertEqual(rules.preferred_aspects("thorax", "pronotum")[0], "dorsal")
        self.assertEqual(rules.preferred_aspects("legs", "protibia")[0], "ventral")
        self.assertGreater(
            rules.aspect_score("posterior", "elytra", "elytral declivity"),
            rules.aspect_score("dorsal", "elytra", "elytral declivity"),
        )
        self.assertGreater(
            rules.aspect_score("frontal", "head", "frons"),
            rules.aspect_score("ventral", "head", "frons"),
        )

    def test_part_scaled_tolerance_radii(self):
        self.assertEqual(rules.pin_radius("pronotum", "thorax"), 0.18)
        self.assertEqual(rules.pin_radius("elytra", "elytra"), 0.18)
        self.assertEqual(rules.pin_radius("thorax", "thorax"), 0.18)
        self.assertEqual(rules.pin_radius("abdomen", "abdomen"), 0.18)
        self.assertEqual(rules.pin_radius("elytral declivity", "elytra"), 0.14)
        self.assertEqual(rules.pin_radius("frons", "head"), 0.14)
        self.assertEqual(rules.pin_radius("legs", "legs"), 0.14)
        self.assertEqual(rules.pin_radius("scutellum", "scutellum"), 0.10)
        self.assertEqual(rules.pin_radius("antennal club", "antenna"), 0.10)
        self.assertEqual(rules.pin_radius("declivital spine", "elytra"), 0.10)

    def test_parse_pin_and_roi_to_image(self):
        self.assertEqual(rules.parse_pin("0.42", "0.73"), (0.42, 0.73))
        # Slight border clicks within [-0.1, 1.1] are accepted without crashing
        self.assertEqual(rules.parse_pin(-0.04, 1.05), (-0.04, 1.05))
        for bad_x, bad_y in ((None, 0.5), ("abc", 0.5), (float("nan"), 0.5), (float("inf"), 0.5), (1.5, 0.5), (-0.5, 0.5)):
            with self.assertRaises(ValueError):
                rules.parse_pin(bad_x, bad_y)
        ix, iy = rules.roi_to_image(0.5, 0.25, 0.1, 0.2, 0.4, 0.4)
        self.assertAlmostEqual(ix, 0.3, places=5)
        self.assertAlmostEqual(iy, 0.3, places=5)
        self.assertEqual(rules.roi_to_image(None, 0.5, 0.1, 0.2, 0.4, 0.4), (None, None))

    def test_geometric_median_handles_outliers_and_edge_cases(self):
        self.assertEqual(rules.geometric_median([]), (None, None, None))
        self.assertEqual(rules.geometric_median([(0.3, 0.4)]), (0.3, 0.4, 0.0))
        mx, my, spread = rules.geometric_median([(0.2, 0.2), (0.4, 0.2)])
        self.assertAlmostEqual(mx, 0.3, places=4)
        self.assertAlmostEqual(my, 0.2, places=4)
        self.assertAlmostEqual(spread, 0.1, places=4)
        # Coincident points must not divide by zero
        self.assertEqual(rules.geometric_median([(0.5, 0.5), (0.5, 0.5), (0.5, 0.5)]), (0.5, 0.5, 0.0))
        # Outlier robustness: 4 tight points near (0.20, 0.20) + 1 far outlier at (0.95, 0.95)
        pts = [(0.20, 0.20), (0.21, 0.19), (0.19, 0.21), (0.20, 0.22), (0.95, 0.95)]
        mx, my, spread = rules.geometric_median(pts)
        self.assertLess(math.hypot(mx - 0.20, my - 0.20), 0.04)
        self.assertLess(spread, 0.04)

    def test_settle_pins_visible_scattered_and_not_visible(self):
        # Tight cluster of 3 settles visible
        res = rules.settle_pins([(0.50, 0.40), (0.52, 0.41), (0.49, 0.39)], 0, radius=0.14)
        self.assertTrue(res.settled)
        self.assertFalse(res.not_visible)
        self.assertAlmostEqual(res.x, 0.50, delta=0.03)
        self.assertAlmostEqual(res.y, 0.40, delta=0.03)
        self.assertEqual(res.inliers, 3)
        self.assertEqual(res.total, 3)

        # Too few points (<3) stays unsettled
        res_few = rules.settle_pins([(0.50, 0.40), (0.51, 0.41)], 0, radius=0.14)
        self.assertFalse(res_few.settled)

        # Scattered pins beyond radius fail to settle
        res_far = rules.settle_pins([(0.10, 0.10), (0.50, 0.50), (0.90, 0.90)], 0, radius=0.14)
        self.assertFalse(res_far.settled)

        # 3 not_visible out of 4 (75%) settles as not_visible=True
        res_nv = rules.settle_pins([(0.50, 0.40)], 3, radius=0.14, min_players=3, share=0.75)
        self.assertTrue(res_nv.settled)
        self.assertTrue(res_nv.not_visible)
        self.assertIsNone(res_nv.x)

        # 3 tight pins + 2 not_visible -> 3/5 = 0.60 < 0.75 -> unsettled
        res_split = rules.settle_pins([(0.50, 0.40), (0.51, 0.40), (0.49, 0.41)], 2, radius=0.14)
        self.assertFalse(res_split.settled)

    def test_score_check_photo_covers_all_outcomes(self):
        gold = rules.ConsensusState(settled=True, not_visible=False, x=0.5, y=0.5, curator_verified=True)
        nv_gold = rules.ConsensusState(settled=True, not_visible=True, curator_verified=False)

        # Skip is always free
        o_skip = rules.score_check_photo("skip", "real", pin_check=False, consensus=gold, radius=0.14)
        self.assertEqual((o_skip.right, o_skip.points, o_skip.pin_hit), (None, 0.0, None))

        # Not visible: unsettled or agreed -> flat +0.5; visible gold -> 0 & pin_hit=False (anti-farm)
        o_nv_open = rules.score_check_photo("not_visible", "real", pin_check=False, consensus=None, radius=0.14)
        self.assertEqual((o_nv_open.points, o_nv_open.right, o_nv_open.proof), (rules.NOT_VISIBLE_POINTS, None, None))
        o_nv_unpaid = rules.score_check_photo("not_visible", "real", pin_check=False, consensus=None, radius=0.14, paid=False)
        self.assertEqual((o_nv_unpaid.points, o_nv_unpaid.right), (0.0, None))
        o_nv_hit = rules.score_check_photo("not_visible", "real", pin_check=False, consensus=nv_gold, radius=0.14)
        self.assertEqual((o_nv_hit.points, o_nv_hit.right), (rules.NOT_VISIBLE_POINTS, True))
        o_nv_gold = rules.score_check_photo("not_visible", "settled", pin_check=True, consensus=gold, radius=0.14)
        self.assertEqual((o_nv_gold.points, o_nv_gold.pin_hit, o_nv_gold.proof), (0.0, False, False))

        # Hidden pin check (medium radius 0.14 -> 1.0x): hit earns +5 with proof=True; miss costs -5 with proof=False
        o_hit = rules.score_check_photo(
            "match", "settled", pin_check=True, pin_only=True, pin_x=0.52, pin_y=0.48, consensus=gold, radius=0.14,
        )
        self.assertEqual((o_hit.right, o_hit.pin_hit, o_hit.proof, o_hit.points), (True, True, True, 5.0))
        o_miss = rules.score_check_photo(
            "match", "settled", pin_check=True, pin_only=True, pin_x=0.90, pin_y=0.90, consensus=gold, radius=0.14,
        )
        self.assertEqual((o_miss.right, o_miss.pin_hit, o_miss.proof, o_miss.points), (False, False, False, -5.0))

        # Open pin-only annotation on unsettled SURE photo (medium -> +3.0 upfront), NEVER grants right=True or proof=True
        o_open_sure = rules.score_check_photo(
            "match", "sure", pin_check=False, pin_only=True, pin_x=0.51, pin_y=0.49, consensus=None, radius=0.14,
        )
        self.assertEqual((o_open_sure.right, o_open_sure.pin_hit, o_open_sure.proof, o_open_sure.points), (None, None, None, 3.0))

        # Open pin-only that later settles in agreement gets retroactive +3 bonus (6.0 total on medium), still proof=None
        o_retro_pin = rules.score_check_photo(
            "match", "real", pin_check=False, pin_only=True, pin_x=0.51, pin_y=0.49, consensus=gold, radius=0.14,
        )
        self.assertEqual((o_retro_pin.right, o_retro_pin.pin_hit, o_retro_pin.proof, o_retro_pin.points), (None, True, None, 6.0))

        # Honest mismatch on real/sure earns work points (medium open pin +3); on settled earns 0
        o_mis_real = rules.score_check_photo("mismatch", "real", pin_check=False, pin_only=True, pin_x=0.5, pin_y=0.5, consensus=None, radius=0.14)
        self.assertEqual((o_mis_real.right, o_mis_real.points), (None, 3.0))
        o_mis_set = rules.score_check_photo("mismatch", "settled", pin_check=True, pin_x=0.5, pin_y=0.5, consensus=gold, radius=0.14)
        self.assertEqual((o_mis_set.right, o_mis_set.points), (False, 0.0))

        # Legacy check_photo wrong_opt: unsettled REAL earns 0; checked SETTLED/SURE costs -5 with proof=False
        o_wrong_real = rules.score_check_photo("wrong_opt", "real", pin_check=False, consensus=None, radius=0.14)
        self.assertEqual((o_wrong_real.right, o_wrong_real.points, o_wrong_real.proof), (False, 0.0, None))
        o_wrong_sure = rules.score_check_photo("wrong_opt", "sure", pin_check=False, consensus=gold, radius=0.14)
        self.assertEqual((o_wrong_sure.right, o_wrong_sure.points, o_wrong_sure.proof), (False, -5.0, False))

        # Unpaid (reliability guard) zeroes positive work/bonus but keeps check miss penalty (-5.0 on medium)
        o_unpaid = rules.score_check_photo("match", "real", pin_check=False, pin_only=True, pin_x=0.5, pin_y=0.5, consensus=gold, radius=0.14, paid=False)
        self.assertEqual(o_unpaid.points, 0.0)
        o_unpaid_miss = rules.score_check_photo("match", "settled", pin_check=True, pin_only=True, pin_x=0.9, pin_y=0.9, consensus=gold, radius=0.14, paid=False)
        self.assertEqual(o_unpaid_miss.points, -5.0)

    def test_score_match_beetle(self):
        self.assertEqual(rules.score_match_beetle("match", "real").points, 20.0)
        self.assertEqual(rules.score_match_beetle("wrong_opt", "real").points, -10.0)
        self.assertEqual(rules.score_match_beetle("wrong_opt", "settled").points, -10.0)
        self.assertEqual(rules.score_match_beetle("wrong_opt", "sure").points, -10.0)
        self.assertEqual(rules.score_match_beetle("skip", "settled").points, 0.0)


# ---------------------------------------------------------------------------
# Engine, Views, Consensus, Seeding, Export, Pins & Unified Scoring Tests
# ---------------------------------------------------------------------------
class MorphGameBase(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        morph_game.clear_cache()
        self.player = User.objects.create_user("morph_player", password="pw")
        self.other = User.objects.create_user("morph_other", password="pw")
        self.curator = User.objects.create_superuser("morph_curator", password="pw")
        for who in (self.player, self.other, self.curator):
            GamePreference.objects.update_or_create(player=who, defaults={"kept_perks": ["morphology"]})

    def _make_jpg(self, rel_path="tests/morph_specimen.jpg", size=(600, 480)):
        full = Path(self.media_root) / rel_path
        full.parent.mkdir(parents=True, exist_ok=True)
        img = Image.new("RGB", size, (140, 90, 50))
        img.save(full, format="JPEG")
        return rel_path

    def _make_species_with_specimen(
        self,
        sp_id,
        sci_name,
        *,
        subfamily="Testinae",
        tribe="Testini",
        genus="Testus",
        aspect="dorsal",
        validated=True,
        with_file=False,
        bbox=(0.1, 0.2, 0.5, 0.5),
        image_width=None,
        image_height=None,
        multi=None,
    ):
        taxon = make_taxon(
            valid_species_id=sp_id,
            scientific_name=sci_name,
            subfamily=subfamily,
            tribe=tribe,
            genus=genus,
            species=sci_name.split()[-1],
        )
        img_fields = {"is_validated": validated}
        if multi is not None:
            img_fields["image_has_multiple_individuals"] = multi
        if with_file:
            w = image_width or 600
            h = image_height or 480
            img_fields["image_file"] = self._make_jpg(f"tests/{sp_id}.jpg", size=(w, h))
            img_fields["image_width"] = w
            img_fields["image_height"] = h
        else:
            if image_width is not None:
                img_fields["image_width"] = image_width
            if image_height is not None:
                img_fields["image_height"] = image_height
        image = make_image(**img_fields)
        beetle = make_beetle(
            image=image,
            taxon=taxon,
            bbox=None,
            bbox_is_validated=validated,
            aspect=aspect,
            bbox_x=bbox[0],
            bbox_y=bbox[1],
            bbox_width=bbox[2],
            bbox_height=bbox[3],
        )
        return taxon, image, beetle

    def _add_trait(
        self,
        fact_id,
        sp_id,
        *,
        target="pronotum.sculpture",
        label="smooth",
        group="pronotum",
        region="thorax",
        aspect="sculpture",
        sex="",
        level="medium",
    ):
        return KnowledgeFact.objects.create(
            fact_id=fact_id,
            subject=f"species:{sp_id}",
            section="traits",
            predicate="has_character_state",
            target=target,
            label=label,
            group=group,
            region=region,
            aspect=aspect,
            sex=sex,
            statement=f"{group} {aspect}: {label}",
            level=level,
            in_release=True,
        )

    def _seed_four_species(self, *, with_files=False):
        """Create 4 synthetic species with distinct states for pronotum.sculpture and head.frons."""
        specs = [
            ("M-1", "Testus alpha", "Testini", "Testus", "smooth", "convex"),
            ("M-2", "Testus beta", "Testini", "Testus", "punctate", "flat"),
            ("M-3", "Testus gamma", "Testini", "Testus", "asperate", "concave"),
            ("M-4", "Alterus delta", "Alterini", "Alterus", "granulate", "sulcate"),
        ]
        out = {}
        for i, (sid, name, tribe, genus, pron_state, frons_state) in enumerate(specs, start=1):
            tx, im, b = self._make_species_with_specimen(
                sid, name, tribe=tribe, genus=genus, aspect="dorsal", with_file=with_files,
            )
            f1 = self._add_trait(f"mf-p-{i}", sid, target="pronotum.sculpture", label=pron_state,
                                 group="pronotum", region="thorax", aspect="sculpture")
            f2 = self._add_trait(f"mf-f-{i}", sid, target="frons.surface", label=frons_state,
                                 group="frons", region="head", aspect="surface")
            out[sid] = {"taxon": tx, "image": im, "beetle": b, "pron_fact": f1, "frons_fact": f2}
        morph_game.clear_cache()
        return out


class MorphEngineAndSecurityTests(MorphGameBase):
    def test_available_respects_visibility_validation_and_labels(self):
        self.assertFalse(morph_game.available())
        # Hidden internal trait + validated beetle -> still unavailable
        self._make_species_with_specimen("H-1", "Hiddus one", aspect="dorsal", validated=True)
        self._add_trait("hf-1", "H-1", target="genitalia.aedeagus", label="curved",
                        group="aedeagus", region="genitalia", aspect="shape")
        morph_game.clear_cache()
        self.assertFalse(morph_game.available())

        # Label photo + visible trait -> still unavailable
        self._make_species_with_specimen("L-1", "Labelus one", aspect="label", validated=True)
        self._add_trait("lf-1", "L-1", target="pronotum.shape", label="oval",
                        group="pronotum", region="thorax", aspect="shape")
        morph_game.clear_cache()
        self.assertFalse(morph_game.available())

        # Unvalidated photo + visible trait -> still unavailable
        self._make_species_with_specimen("U-1", "Unvalus one", aspect="dorsal", validated=False)
        self._add_trait("uf-1", "U-1", target="pronotum.shape", label="oval",
                        group="pronotum", region="thorax", aspect="shape")
        morph_game.clear_cache()
        self.assertFalse(morph_game.available())

        # Validated dorsal photo + visible trait -> available!
        self._make_species_with_specimen("V-1", "Validus one", aspect="dorsal", validated=True)
        self._add_trait("vf-1", "V-1", target="pronotum.shape", label="oval",
                        group="pronotum", region="thorax", aspect="shape")
        morph_game.clear_cache()
        self.assertTrue(morph_game.available())

    @override_settings(GAME_MORPH_PIN_REVIEW_SHARE=0.0)
    def test_check_photo_zero_anticheat_leakage_and_mcq_decoy_exclusion(self):
        data = self._seed_four_species()
        # Give M-1 a second state ("punctate") for pronotum.sculpture so it MUST NOT appear as a decoy for M-1!
        self._add_trait("mf-p-1b", "M-1", target="pronotum.sculpture", label="punctate",
                        group="pronotum", region="thorax", aspect="sculpture")
        GamePreference.objects.update_or_create(
            player=self.player, defaults={"focus_rank": "genus", "focus_value": "Testus"},
        )

        # Serve specifically M-1 by deleting M-2/M-3's beetles? Easier: check all check_photo rows across species
        with mock.patch("beetlesgallery.beetles_app.morph_game.random.choice", side_effect=lambda seq: seq[0]):
            row = morph_game.next_question(self.player, submode="locate", region="thorax")
        self.assertIsNotNone(row)
        self.assertEqual(row.format, MorphGameAnswer.Format.CHECK_PHOTO)
        q = morph_game.question(row)

        # Anti-cheat: zero leakage of answer index, beetle ID, species ID, or species name!
        serialized = json.dumps(q)
        for forbidden_key in ("candidate_index", "target_slot", "beetle_id", "species_id", "species_name", "fact_id", "kind"):
            self.assertNotIn(forbidden_key, q)
        for sp in data.values():
            self.assertNotIn(str(sp["beetle"].id), serialized)
            self.assertNotIn(sp["taxon"].scientific_name, serialized)

        # Unsettled Locate card is single-step pin-only (no Step 2 MCQ options or hidden trait leakage)
        self.assertTrue(q["needs_pin"])
        self.assertEqual(q["mode"], "pin")
        self.assertFalse(q["is_mcq"])
        self.assertEqual(q["options"], [])
        self.assertEqual(q["statement_prompt"], "")

        # Pending resume returns the exact same unanswered row
        row_again = morph_game.next_question(self.player, submode="locate", region="thorax")
        self.assertEqual(row_again.pk, row.pk)

        # Spotlight MCQ on a settled photo excludes the species' own alternate state ("punctate") from decoys
        row.delete()
        MorphPartConsensus.objects.create(
            beetle_id=str(data["M-1"]["beetle"].id),
            subject="species:M-1",
            body_part="pronotum",
            body_region="thorax",
            x=0.5,
            y=0.4,
            settled=True,
            curator_verified=True,
        )
        # Keep only M-1 in focus so we inspect M-1's spotlight MCQ deterministically
        GamePreference.objects.filter(player=self.player).update(focus_rank="", focus_value="")
        with mock.patch("beetlesgallery.beetles_app.morph_game.random.random", return_value=0.95):
            row_mcq = morph_game.next_question(self.player, submode="locate", region="thorax", group="species:M-1")
        self.assertIsNotNone(row_mcq)
        q_mcq = morph_game.question(row_mcq)
        self.assertFalse(q_mcq["needs_pin"])
        self.assertTrue(q_mcq["is_mcq"])
        opt_labels = [o["label"].lower() for o in q_mcq["options"]]
        recorded = row_mcq.shown["recorded_state"].lower()
        other_own = "punctate" if recorded == "smooth" else "smooth"
        self.assertIn(recorded, opt_labels)
        self.assertNotIn(other_own, opt_labels)

    def test_match_beetle_distractor_disjointness_and_zero_leakage(self):
        data = self._seed_four_species()
        row = morph_game.next_question(self.player, submode="match", region="thorax")
        self.assertIsNotNone(row)
        self.assertEqual(row.format, MorphGameAnswer.Format.MATCH_BEETLE)
        q = morph_game.question(row)
        self.assertEqual(len(q["photos"]), 4)

        serialized = json.dumps(q)
        for forbidden_key in ("target_slot", "candidate_index", "beetle_id", "species_id", "species_name"):
            self.assertNotIn(forbidden_key, q)
        for sp in data.values():
            self.assertNotIn(str(sp["beetle"].id), serialized)
            self.assertNotIn(sp["taxon"].scientific_name, serialized)

        # Verify target state does NOT belong to any distractor species
        target_slot = row.shown["target_slot"]
        target_state = row.shown["recorded_state"].strip().lower()
        slots = row.shown["slots"]
        for i, sl in enumerate(slots):
            slot_state = sl["state"].strip().lower()
            if i == target_slot:
                self.assertEqual(slot_state, target_state)
            else:
                self.assertNotEqual(slot_state, target_state)

    def test_skip_is_free_and_deferred_and_not_visible_settled_is_skipped(self):
        data = self._seed_four_species()
        row = morph_game.next_question(self.player, submode="locate", region="thorax")
        answered, fresh = morph_game.answer(self.player, row.pk, "skip")
        self.assertTrue(fresh)
        self.assertEqual(answered.choice, MorphGameAnswer.Choice.SKIP)
        self.assertEqual(answered.points, 0.0)
        self.assertIsNone(answered.right)

        # Next question prefers a different fact/photo rather than repeating the skipped one immediately
        row2 = morph_game.next_question(self.player, submode="locate", region="thorax")
        self.assertIsNotNone(row2)
        self.assertNotEqual(row2.fact_id, row.fact_id)

        # Mark all thorax pronotum parts on M-1..M-3 as settled not_visible=True -> engine skips them
        for sid in ("M-1", "M-2", "M-3"):
            MorphPartConsensus.objects.create(
                beetle_id=str(data[sid]["beetle"].id),
                subject=f"species:{sid}",
                body_part="pronotum",
                body_region="thorax",
                not_visible=True,
                settled=True,
            )
        row2.delete()
        row3 = morph_game.next_question(self.player, submode="locate", region="thorax")
        self.assertIsNotNone(row3)
        self.assertEqual(row3.subject, "species:M-4")

    @override_settings(GAME_MORPH_PIN_REVIEW_SHARE=0.0)
    def test_answer_validation_idempotency_mismatch_flag_and_post_flag(self):
        data = self._seed_four_species()
        KnowledgeOpenGroup.objects.create(subject="genus:Testus", opened_by=self.curator)
        row = morph_game.next_question(self.player, submode="locate", region="thorax")

        # Missing pin when needs_pin=True raises Refused
        with self.assertRaises(morph_game.Refused):
            morph_game.answer(self.player, row.pk, "opt:0")
        # Out-of-bounds pin raises Refused
        with self.assertRaises(morph_game.Refused):
            morph_game.answer(self.player, row.pk, "opt:0", pin_x=2.5, pin_y=0.5)

        # Honest mismatch on open-group species earns work points and submits KnowledgeVote(agrees=False)
        if row.subject == "species:M-4":
            KnowledgeOpenGroup.objects.create(subject="genus:Alterus", opened_by=self.curator)
        ans, fresh = morph_game.answer(self.player, row.pk, "none", pin_x=0.5, pin_y=0.4, text="Looks different")
        self.assertTrue(fresh)
        self.assertEqual(ans.choice, MorphGameAnswer.Choice.MISMATCH)
        self.assertEqual(ans.points, 2.0)  # pronotum is a large part (0.7x -> +2.0 open pin)
        self.assertEqual(ans.flag, MorphGameAnswer.Flag.SENT)
        self.assertTrue(KnowledgeVote.objects.filter(fact_id=row.fact_id, user=self.player, agrees=False).exists())

        # Double-submit is idempotent (fresh=False, no duplicate points)
        ans2, fresh2 = morph_game.answer(self.player, row.pk, "none", pin_x=0.5, pin_y=0.4)
        self.assertFalse(fresh2)
        self.assertEqual(ans2.pk, ans.pk)

        # Closed group mismatch does not crash (silently skips vote when group is not open)
        # Frons is hidden in dorsal views, so give M-1 a frontal specimen photo for region="head"
        frontal_img = make_image(is_validated=True)
        make_beetle(
            image=frontal_img,
            taxon=data["M-1"]["taxon"],
            bbox=None,
            bbox_is_validated=True,
            aspect="frontal",
            bbox_x=0.1,
            bbox_y=0.2,
            bbox_width=0.5,
            bbox_height=0.5,
        )
        morph_game.clear_cache()
        KnowledgeOpenGroup.objects.all().delete()
        row_closed = morph_game.next_question(self.player, submode="locate", region="head")
        ans_closed, fresh_closed = morph_game.answer(self.player, row_closed.pk, "none", pin_x=0.5, pin_y=0.2)
        self.assertTrue(fresh_closed)
        self.assertEqual(ans_closed.points, 3.0)  # frons is a medium part (1.0x -> +3.0 open pin)
        self.assertEqual(ans_closed.flag, "")

        # Post-answer flag works on an answered row when group is open
        KnowledgeOpenGroup.objects.create(subject=f"genus:{data['M-1']['taxon'].genus}", opened_by=self.curator)
        KnowledgeOpenGroup.objects.create(subject=f"genus:{data['M-4']['taxon'].genus}", opened_by=self.curator)
        flagged = morph_game.flag(self.player, row_closed.pk, KnowledgeVote.Reason.DOUBTFUL, "Unclear on photo")
        self.assertEqual(flagged.flag, MorphGameAnswer.Flag.SENT)
        self.assertTrue(KnowledgeVote.objects.filter(fact_id=row_closed.fact_id, user=self.player, agrees=False).exists())

    def test_crop_ownership_and_access_control(self):
        self._seed_four_species(with_files=True)
        row = morph_game.next_question(self.player, submode="locate", region="thorax")

        # Owner gets 200 image bytes
        self.client.force_login(self.player)
        res = self.client.get(reverse("morph_game_crop", args=[row.pk, 0, "small"]))
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res["Content-Type"].startswith("image/"))

        # Out-of-range slot and bad size return 404
        self.assertEqual(self.client.get(reverse("morph_game_crop", args=[row.pk, 3, "small"])).status_code, 404)
        self.assertEqual(self.client.get(reverse("morph_game_crop", args=[row.pk, 0, "huge"])).status_code, 404)

        # Another player gets 404 (cannot read someone else's row crop!)
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(reverse("morph_game_crop", args=[row.pk, 0, "small"])).status_code, 404)

        # Legacy curator seed routes are removed (404)
        self.client.force_login(self.curator)
        self.assertEqual(self.client.get("/game/morphology/seed/").status_code, 404)


class MorphConsensusSeedingExportAndUnifiedScoreTests(MorphGameBase):
    def _make_proven_players(self, n=3):
        players = []
        for i in range(n):
            u = User.objects.create_user(f"proven_{i}", password="pw")
            # Create 5 passed pin checks so count_again preserves proven=True!
            for j in range(5):
                MorphGameAnswer.objects.create(
                    player=u,
                    question=f"q-gold-{i}-{j}",
                    format=MorphGameAnswer.Format.CHECK_PHOTO,
                    kind=MorphGameAnswer.Kind.SETTLED,
                    subject="species:SEED-0",
                    body_part="pronotum",
                    body_region="thorax",
                    beetle_id=f"00000000-0000-0000-0000-00000000000{j}",
                    pin_x=0.5,
                    pin_y=0.5,
                    pin_check=True,
                    pin_hit=True,
                    choice=MorphGameAnswer.Choice.MATCH,
                    paid=True,
                    right=True,
                    points=10.0,
                    points_first=10.0,
                    answered_at=timezone.now() - timedelta(minutes=10 - j),
                )
            scores.count_again({u.pk})
            self.assertTrue(MorphGamePlayer.objects.get(pk=u.pk).proven)
            players.append(u)
        return players

    def _create_pending_check_row(self, player, beetle, fact):
        return MorphGameAnswer.objects.create(
            player=player,
            question=f"q-{fact.fact_id}",
            format=MorphGameAnswer.Format.CHECK_PHOTO,
            kind=MorphGameAnswer.Kind.REAL,
            fact_id=fact.fact_id,
            subject=fact.subject,
            character=fact.target,
            body_part="pronotum",
            body_region="thorax",
            beetle_id=str(beetle.id),
            shown={
                "format": "check_photo",
                "mode": "pin",
                "beetle_id": str(beetle.id),
                "species_id": beetle.depicts_valid_name_id,
                "species_name": beetle.taxon.scientific_name,
                "body_part": "pronotum",
                "body_part_display": "pronotum",
                "body_region": "thorax",
                "character_label": "sculpture",
                "recorded_state": fact.label,
                "sex": "",
                "view": beetle.aspect or "",
                "needs_pin": True,
                "radius": 0.18,
            },
            pin_check=False,
        )

    def test_three_proven_players_settle_consensus_and_earn_retroactive_bonus(self):
        data = self._seed_four_species()
        beetle = data["M-1"]["beetle"]
        fact = data["M-1"]["pron_fact"]
        p1, p2, p3 = self._make_proven_players(3)

        r1 = self._create_pending_check_row(p1, beetle, fact)
        r2 = self._create_pending_check_row(p2, beetle, fact)
        r3 = self._create_pending_check_row(p3, beetle, fact)

        a1, _ = morph_game.answer(p1, r1.pk, "pin", pin_x=0.50, pin_y=0.35)
        self.assertEqual(a1.points, 2.0)
        self.assertFalse(MorphPartConsensus.objects.get(beetle_id=str(beetle.id), body_part="pronotum").settled)

        a2, _ = morph_game.answer(p2, r2.pk, "pin", pin_x=0.52, pin_y=0.36)
        self.assertEqual(a2.points, 2.6)  # 2.0 open + progressive agreement credit with proven p1
        self.assertFalse(MorphPartConsensus.objects.get(beetle_id=str(beetle.id), body_part="pronotum").settled)

        # Third tight pin settles geometric-median consensus and retroactively awards +2.0 to all three (4.0 total on pronotum)!
        a3, _ = morph_game.answer(p3, r3.pk, "pin", pin_x=0.49, pin_y=0.34)
        cons = MorphPartConsensus.objects.get(beetle_id=str(beetle.id), body_part="pronotum")
        self.assertTrue(cons.settled)
        self.assertFalse(cons.not_visible)
        self.assertFalse(cons.curator_verified)
        self.assertAlmostEqual(cons.x, 0.50, delta=0.03)
        self.assertAlmostEqual(cons.y, 0.35, delta=0.03)

        for row in (a1, a2, a3):
            row.refresh_from_db()
            self.assertTrue(row.pin_hit)
            self.assertEqual(row.points, 4.0)
        self.assertEqual(a1.points_first, 2.0)
        self.assertEqual(a2.points_first, 2.6)

    def test_three_proven_players_settle_not_visible_consensus(self):
        data = self._seed_four_species()
        beetle = data["M-2"]["beetle"]
        fact = data["M-2"]["pron_fact"]
        p1, p2, p3 = self._make_proven_players(3)

        rows = [self._create_pending_check_row(p, beetle, fact) for p in (p1, p2, p3)]
        for p, r in zip((p1, p2, p3), rows):
            morph_game.answer(p, r.pk, "not_visible")

        cons = MorphPartConsensus.objects.get(beetle_id=str(beetle.id), body_part="pronotum")
        self.assertTrue(cons.settled)
        self.assertTrue(cons.not_visible)
        self.assertEqual(cons.n_not_visible, 3)
        for r in rows:
            r.refresh_from_db()
            self.assertEqual(r.points, rules.NOT_VISIBLE_POINTS)
            self.assertTrue(r.right)

    def test_curator_verified_consensus_rescores_existing_answers_and_takes_priority(self):
        data = self._seed_four_species()
        beetle = data["M-1"]["beetle"]
        fact = data["M-1"]["pron_fact"]
        r_near = self._create_pending_check_row(self.player, beetle, fact)
        r_far = self._create_pending_check_row(self.other, beetle, fact)
        morph_game.answer(self.player, r_near.pk, "pin", pin_x=0.50, pin_y=0.40)
        morph_game.answer(self.other, r_far.pk, "pin", pin_x=0.95, pin_y=0.95)

        # Curator-verified consensus pin (or future XAI gold target) triggers deterministic rescoring
        cons, _ = MorphPartConsensus.objects.update_or_create(
            beetle_id=str(beetle.id),
            body_part="pronotum",
            defaults={
                "subject": "species:M-1",
                "body_region": "thorax",
                "x": 0.50,
                "y": 0.40,
                "spread": 0.0,
                "not_visible": False,
                "curator_verified": True,
                "curator": self.curator,
                "settled": True,
            },
        )
        scores.rescore_part(str(beetle.id), "pronotum", consensus_row=cons)

        # Existing near pin receives retroactive +2.0 bonus (4.0 on large pronotum); distant pin marked pin_hit=False (keeps 2.0)
        r_near.refresh_from_db()
        r_far.refresh_from_db()
        self.assertTrue(r_near.pin_hit)
        self.assertEqual(r_near.points, 4.0)
        self.assertFalse(r_far.pin_hit)
        self.assertEqual(r_far.points, 2.0)

        # Recomputing consensus from player pins never overwrites curator-verified coordinates
        scores.recompute_consensus(str(beetle.id), "pronotum", subject="species:M-1", body_region="thorax")
        cons.refresh_from_db()
        self.assertTrue(cons.curator_verified)
        self.assertEqual((cons.x, cons.y), (0.50, 0.40))

    def test_exports_csv_json_taxonomy_data_and_species_page_pins(self):
        data = self._seed_four_species()
        beetle = data["M-1"]["beetle"]
        # Settled curator-verified pin (visible)
        MorphPartConsensus.objects.create(
            beetle_id=str(beetle.id),
            subject="species:M-1",
            body_part="pronotum",
            body_region="thorax",
            x=0.5,
            y=0.4,
            spread=0.0,
            not_visible=False,
            curator_verified=True,
            curator=self.curator,
            settled=True,
        )
        # Unsettled pin (must be excluded from exports & species page!)
        MorphPartConsensus.objects.create(
            beetle_id=str(beetle.id),
            subject="species:M-1",
            body_part="frons",
            body_region="head",
            x=0.2,
            y=0.2,
            settled=False,
        )
        # Settled not_visible pin (must be excluded from species page pins, included in research export)
        MorphPartConsensus.objects.create(
            beetle_id=str(data["M-2"]["beetle"].id),
            subject="species:M-2",
            body_part="pronotum",
            body_region="thorax",
            not_visible=True,
            settled=True,
            curator_verified=False,
        )

        # Export CSV & JSON gated by TAXONOMY_DOWNLOAD
        self.client.force_login(self.player)
        res_csv = self.client.get(reverse("morph_game_export_csv"))
        self.assertEqual(res_csv.status_code, 200)
        body_csv = b"".join(res_csv.streaming_content).decode("utf-8-sig")
        csv_rows = list(csv.DictReader(io.StringIO(body_csv)))
        self.assertEqual(len(csv_rows), 2)
        m1_row = next(r for r in csv_rows if r["species_id"] == "M-1")
        # bbox=(0.1, 0.2, 0.5, 0.5), pin=(0.5, 0.4) -> image=(0.35, 0.40)
        self.assertAlmostEqual(float(m1_row["pin_x_image"]), 0.35, places=5)
        self.assertAlmostEqual(float(m1_row["pin_y_image"]), 0.40, places=5)
        self.assertIn("sculpture: smooth", m1_row["traits"])

        res_json = self.client.get(reverse("morph_game_export_json"))
        self.assertEqual(res_json.status_code, 200)
        payload = json.loads(res_json.content)
        self.assertEqual(payload["count"], 2)
        self.assertEqual({a["species_id"] for a in payload["annotations"]}, {"M-1", "M-2"})

        # Taking TAXONOMY_DOWNLOAD away returns 403
        access_switches.set_person(self.player, {areas.TAXONOMY_DOWNLOAD: access_switches.TAKEN}, self.curator, access_switches.ACCOUNT)
        self.assertEqual(self.client.get(reverse("morph_game_export_csv")).status_code, 403)
        self.assertEqual(self.client.get(reverse("morph_game_export_json")).status_code, 403)

        # Taxonomy -> Data page exposes morph_export summary counts
        self.client.force_login(self.curator)
        res_data = self.client.get(reverse("taxonomy_data"))
        self.assertEqual(res_data.status_code, 200)
        self.assertEqual(
            res_data.context["morph_export"],
            {"total": 2, "consensus": 1, "curator": 1, "species": 2},
        )

        # Direct legacy species URL redirects to Taxonomy Browser; panel exposes morph_pins (settled visible only) & lead_bbox
        photos, n_photos = knowledge.images("M-1")
        self.assertEqual(n_photos, 1)
        self.assertEqual(photos[0]["beetle_id"], str(beetle.id))
        self.assertEqual(photos[0]["bbox"], {"x": 0.1, "y": 0.2, "w": 0.5, "h": 0.5})

        res_sp = self.client.get(reverse("species_page", args=["M-1"]))
        self.assertRedirects(res_sp, f"{reverse('taxonomy_browser')}?species=M-1", fetch_redirect_response=False)

        res_panel = self.client.get(reverse("species_page", args=["M-1"]), {"panel": "1"})
        self.assertEqual(res_panel.status_code, 200)
        self.assertEqual(len(res_panel.context["morph_pins"]), 1)
        self.assertEqual(res_panel.context["morph_pins"][0]["body_part"], "pronotum")
        self.assertEqual(res_panel.context["lead_bbox"], {"x": 0.1, "y": 0.2, "w": 0.5, "h": 0.5})
        self.assertNotContains(res_panel, 'data-testid="taxon-images"')

        # Game navigation pages receive morph_on=True
        GamePreference.objects.update_or_create(
            player=self.curator, defaults={"kept_perks": ["morphology", "fact_check"]},
        )
        self.assertTrue(self.client.get(reverse("game_play", args=["mixed"])).context["morph_on"])
        self.assertTrue(self.client.get(reverse("game_how")).context["morph_on"])
        self.assertTrue(self.client.get(reverse("fact_game")).context["morph_on"])

    def test_unified_player_score_rewards_and_isolation_from_image_and_lit_skills(self):
        data = self._seed_four_species()
        beetle = data["M-1"]["beetle"]
        fact = data["M-1"]["pron_fact"]
        row = self._create_pending_check_row(self.player, beetle, fact)

        # Also add one Fact Check judged answer so chronological merge combines both!
        # Clamp within today so the assertion never flakes right after midnight.
        fact_pts = fact_game_scores.work_points()
        day_start = timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0)
        fact_time = max(timezone.now() - timedelta(minutes=5), day_start)
        FactGameAnswer.objects.create(
            player=self.player,
            question="fg-q1",
            subject="species:M-1",
            section="hosts",
            fact_id="fg-f1",
            source_id="src-1",
            source_shown=True,
            choice="yes",
            points=fact_pts,
            points_first=fact_pts,
            answered_at=fact_time,
        )

        morph_game.answer(self.player, row.pk, "yes", pin_x=0.5, pin_y=0.4)

        # PlayerScore.score combines Fact Check + Morphology (+2.0 for large pronotum open pin)
        expected_total = fact_pts + 2.0
        ps = PlayerScore.objects.get(player=self.player)
        self.assertEqual(ps.score, expected_total)

        # Every sync/recompute entry point agrees identically
        game_scoring.sync_player_scores([self.player.pk])
        ps.refresh_from_db()
        self.assertEqual(ps.score, expected_total)

        fact_game_scores._sync_player_scores([self.player.pk])
        ps.refresh_from_db()
        self.assertEqual(ps.score, expected_total)

        game_scoring.recompute([self.player.pk])
        ps.refresh_from_db()
        self.assertEqual(ps.score, expected_total)

        # Management command recompute_game_scores runs cleanly and preserves unified score
        out = io.StringIO()
        call_command("recompute_game_scores", player=self.player.username, stdout=out)
        self.assertIn("Morphology:", out.getvalue())
        ps.refresh_from_db()
        self.assertEqual(ps.score, expected_total)

        # Daily goal & active_days count Morphology answers (weight 1) + Check the Source (weight 5), total stays image-only (0)
        prog = game_rewards.progress(self.player)
        self.assertEqual(prog["total"], 0)
        self.assertEqual(prog["today"], 6)
        self.assertIn(timezone.localdate(), game_rewards.active_days(self.player))

        # Strict isolation: a pure-Morphology player never gets PlayerSkill, FactGameReader, or PlayerFactSkill
        pure_row = self._create_pending_check_row(self.other, beetle, fact)
        morph_game.answer(self.other, pure_row.pk, "yes", pin_x=0.5, pin_y=0.4)
        call_command("recompute_game_scores", player=self.other.username, stdout=io.StringIO())
        self.assertEqual(PlayerScore.objects.get(player=self.other).score, 2.0)
        self.assertFalse(PlayerSkill.objects.filter(player=self.other).exists())
        self.assertFalse(FactGameReader.objects.filter(player=self.other).exists())
        self.assertFalse(PlayerFactSkill.objects.filter(player=self.other).exists())

    def test_morph_game_http_endpoints_end_to_end(self):
        self._seed_four_species()
        self.client.force_login(self.player)

        res_page = self.client.get(reverse("morph_game"))
        self.assertEqual(res_page.status_code, 200)
        self.assertTrue(res_page.context["available"])
        html = res_page.content.decode("utf-8")
        # Full-viewport play shell suppresses site tabs and preloads the first card directly on GET
        self.assertNotIn('data-testid="section-tabs-bar"', html)
        self.assertNotIn('data-testid="mobile-section-tabs"', html)
        for marker in (
            '<h1 class="page-title">Morphology</h1>',
            'data-testid="mg-header"',
            'data-testid="mg-exit"',
            f'href="{reverse("game_home")}"',
            'data-testid="mg-level-bar"',
            'data-testid="mg-goal-chip"',
            'data-testid="mg-history-btn"',
            'data-testid="progress-pop"',
            'data-testid="mg-mode-stats-section"',
            'data-mg-preloaded="1"',
            "0 today &middot; goal 20",
        ):
            self.assertIn(marker, html)
        self.assertNotIn(">0/20<", html)
        self.assertEqual(MorphGameAnswer.objects.filter(player=self.player, choice="").count(), 1)
        # Reloading GET reuses the same pending card without creating duplicates
        self.client.get(reverse("morph_game"))
        self.assertEqual(MorphGameAnswer.objects.filter(player=self.player, choice="").count(), 1)

        res_next = self.client.post(reverse("morph_game_next"), {"submode": "locate", "region": "thorax"})
        self.assertEqual(res_next.status_code, 200)
        body_next = res_next.json()
        self.assertIn("card", body_next)
        self.assertIn("focus_label", body_next)

        pending = MorphGameAnswer.objects.filter(
            player=self.player, choice="", format=MorphGameAnswer.Format.CHECK_PHOTO, body_region="thorax",
        ).latest("pk")
        self.assertIsNotNone(pending)

        res_ans = self.client.post(
            reverse("morph_game_answer"),
            {"id": str(pending.pk), "pick": "not_visible"},
        )
        self.assertEqual(res_ans.status_code, 200)
        body_ans = res_ans.json()
        self.assertIn("card", body_ans)
        self.assertIn("stats", body_ans)
        self.assertIn("events", body_ans)
        self.assertIn("progress", body_ans)
        self.assertEqual(
            set(body_ans["progress"]),
            {
                "today", "goal", "goal_met", "streak", "streak_step", "level_pct",
                "level", "level_name", "level_icon", "level_progress", "score", "next_at",
            },
        )

        # Also exercise Match the Beetle question + result rendering end-to-end
        res_match = self.client.post(reverse("morph_game_next"), {"submode": "match", "region": "thorax"})
        self.assertEqual(res_match.status_code, 200)
        self.assertIn("mg-match-card", res_match.json()["card"])
        pending_match = MorphGameAnswer.objects.filter(
            player=self.player, choice="", format=MorphGameAnswer.Format.MATCH_BEETLE, body_region="thorax",
        ).latest("pk")
        self.assertIsNotNone(pending_match)
        res_match_ans = self.client.post(
            reverse("morph_game_answer"),
            {"id": str(pending_match.pk), "pick": "slot:0"},
        )
        self.assertEqual(res_match_ans.status_code, 200)
        self.assertIn("mg-match-results", res_match_ans.json()["card"])

    def test_game_home_shows_morphology_card_only_when_available(self):
        GamePreference.objects.filter(player=self.player).update(kept_perks=[], granted_perks=[])
        self.client.force_login(self.player)
        # Unavailable initially -> morph_card is None and Morphology Map / Morpho Pair cards are hidden
        res_off = self.client.get(reverse("game_home"))
        self.assertEqual(res_off.status_code, 200)
        self.assertIsNone(res_off.context["morph_card"])
        self.assertIsNone(res_off.context["morph_locate_card"])
        self.assertIsNone(res_off.context["morph_pair_card"])
        self.assertNotContains(res_off, 'data-testid="game-card-morph-locate"')
        self.assertNotContains(res_off, 'data-testid="game-card-morph-pair"')

        # Once a species has a visible morphology trait + validated photo, cards appear with player stats
        self._seed_four_species()
        MorphGamePlayer.objects.create(
            player=self.player, answers=6, pins=4, checks=4, checks_right=3, points=54.6, proven=False,
        )
        res_on = self.client.get(reverse("game_home"))
        self.assertEqual(res_on.status_code, 200)
        self.assertEqual(
            res_on.context["morph_card"],
            {
                "answers": 6,
                "pins": 4,
                "checks": 4,
                "accuracy": 0.75,
                "points": 55,
                "locked": False,
                "unlock_level": 1,
            },
        )
        self.assertFalse(res_on.context["morph_locate_card"]["locked"])
        self.assertEqual(res_on.context["morph_locate_card"]["unlock_level"], 1)
        self.assertTrue(res_on.context["morph_pair_card"]["locked"])
        self.assertEqual(res_on.context["morph_pair_card"]["unlock_level"], 3)
        self.assertContains(res_on, 'data-testid="game-card-morph-locate"')
        self.assertContains(res_on, 'data-testid="game-card-morph-pair"')


# ---------------------------------------------------------------------------
# Quality Filtering, Identifiability Proofs, Ranking & In-Game Photo Flagging
# ---------------------------------------------------------------------------
class MorphQualityAndPhotoFlagTests(MorphGameBase):
    def _make_check_answer(self, player, roi, *, idx, correct=True, points=None):
        rnd, _ = GameRound.objects.get_or_create(player=player, mode=GameRound.Mode.CLASSIFY)
        ans = GameAnswer.objects.create(
            round=rnd,
            player=player,
            mode=GameRound.Mode.CLASSIFY,
            index=idx,
            is_check=True,
            skipped=False,
            roi=roi,
            correct_subfamily=correct if points is None else None,
        )
        if points is not None:
            AnswerPoints.objects.create(answer=ans, points=points, basis=AnswerPoints.Basis.TRUTH)
        return ans

    def _make_unvalidated_roi_on_validated_image(self, sp_id, sci_name):
        taxon, image, beetle = self._make_species_with_specimen(
            sp_id, sci_name, validated=False, image_width=800, image_height=600,
        )
        # Simulate an image marked validated whose ROI bbox has not yet been curator-validated
        ImageAsset.objects.filter(pk=image.pk).update(is_validated=True)
        image.refresh_from_db()
        beetle.refresh_from_db()
        return taxon, image, beetle

    def test_open_game_report_excludes_roi_from_available_and_next_question(self):
        _, _, beetle = self._make_species_with_specimen("REP-1", "Reportus one", validated=True)
        self._add_trait("rep-f1", "REP-1", label="smooth")
        morph_game.clear_cache()
        self.assertTrue(morph_game.available())
        self.assertIsNotNone(morph_game.next_question(self.player, submode="locate", region="thorax"))

        # Open GameReport removes the ROI from both available() and pending/new next_question()
        GameReport.objects.create(
            roi=beetle,
            reporter=self.other,
            reason=GameReport.Reason.BAD_IMAGE,
            status=GameReport.Status.OPEN,
        )
        morph_game.clear_cache()
        self.assertFalse(morph_game.available())
        self.assertIsNone(morph_game.next_question(self.player, submode="locate", region="thorax"))

        # Closing the report makes the ROI eligible again
        GameReport.objects.filter(roi=beetle).update(status=GameReport.Status.CONFIRMED)
        morph_game.clear_cache()
        self.assertTrue(morph_game.available())
        self.assertIsNotNone(morph_game.next_question(self.player, submode="locate", region="thorax"))

    def test_repeated_not_visible_answers_exclude_roi(self):
        _, _, beetle = self._make_species_with_specimen("NV-1", "Hiddenus one", validated=True)
        self._add_trait("nv-f1", "NV-1", label="punctate")
        morph_game.clear_cache()
        self.assertTrue(morph_game.available())

        # One player marking NOT_VISIBLE is not enough to exclude (threshold default = 2 distinct players)
        MorphGameAnswer.objects.create(
            player=self.player,
            question="nv-q1",
            format=MorphGameAnswer.Format.CHECK_PHOTO,
            subject="species:NV-1",
            body_part="pronotum",
            beetle_id=str(beetle.id),
            choice=MorphGameAnswer.Choice.NOT_VISIBLE,
            answered_at=timezone.now(),
        )
        # Same player marking NOT_VISIBLE a second time still counts as 1 distinct player
        MorphGameAnswer.objects.create(
            player=self.player,
            question="nv-q2",
            format=MorphGameAnswer.Format.CHECK_PHOTO,
            subject="species:NV-1",
            body_part="frons",
            beetle_id=str(beetle.id),
            choice=MorphGameAnswer.Choice.NOT_VISIBLE,
            answered_at=timezone.now(),
        )
        morph_game.clear_cache()
        self.assertTrue(morph_game.available())

        # Second distinct player marking NOT_VISIBLE excludes the ROI
        MorphGameAnswer.objects.create(
            player=self.other,
            question="nv-q3",
            format=MorphGameAnswer.Format.CHECK_PHOTO,
            subject="species:NV-1",
            body_part="pronotum",
            beetle_id=str(beetle.id),
            choice=MorphGameAnswer.Choice.NOT_VISIBLE,
            answered_at=timezone.now(),
        )
        morph_game.clear_cache()
        self.assertFalse(morph_game.available())
        self.assertIsNone(morph_game.next_question(self.player, submode="locate", region="thorax"))

    def test_low_beetle_detective_accuracy_excludes_roi(self):
        _, _, beetle = self._make_species_with_specimen("BAD-1", "Blurryus one", validated=True)
        self._add_trait("bad-f1", "BAD-1", label="smooth")

        # 3 wrong checks (< 4 checks minimum) do NOT exclude yet
        for i in range(3):
            self._make_check_answer(self.other, beetle, idx=i, correct=False)
        morph_game.clear_cache()
        self.assertTrue(morph_game.available())

        # 4th check: 1 right / 4 total = 25% < 30% -> excluded!
        self._make_check_answer(self.other, beetle, idx=3, correct=True)
        morph_game.clear_cache()
        self.assertFalse(morph_game.available())
        self.assertIsNone(morph_game.next_question(self.player, submode="locate", region="thorax"))

        # 5th check right -> 2 / 5 = 40% >= 30% -> admitted again
        self._make_check_answer(self.other, beetle, idx=4, correct=True)
        morph_game.clear_cache()
        self.assertTrue(morph_game.available())

    def test_minimum_crop_pixel_resolution_gate(self):
        # Tiny crop: 200x160 image * 0.5 bbox = 100x80 px (< 160 px) -> excluded
        _, _, tiny = self._make_species_with_specimen(
            "PX-TINY", "Tinus one", validated=True, image_width=200, image_height=160, bbox=(0.1, 0.1, 0.5, 0.5),
        )
        self._add_trait("px-f-tiny", "PX-TINY", label="smooth")
        # Narrow crop: 1000x200 image * 0.5 bbox = 500x100 px (height < 160 px) -> excluded
        _, _, narrow = self._make_species_with_specimen(
            "PX-NARROW", "Narrowus one", validated=True, image_width=1000, image_height=200, bbox=(0.1, 0.1, 0.5, 0.5),
        )
        self._add_trait("px-f-narrow", "PX-NARROW", label="punctate")
        morph_game.clear_cache()
        self.assertFalse(morph_game.available())
        self.assertNotIn(tiny.id, list(morph_game._eligible_beetles_qs().values_list("id", flat=True)))
        self.assertNotIn(narrow.id, list(morph_game._eligible_beetles_qs().values_list("id", flat=True)))

        # Crisp crop: 400x400 image * 0.4 bbox = 160x160 px (>= 160 px) -> included
        _, _, crisp = self._make_species_with_specimen(
            "PX-CRISP", "Crispus one", validated=True, image_width=400, image_height=400, bbox=(0.1, 0.1, 0.4, 0.4),
        )
        self._add_trait("px-f-crisp", "PX-CRISP", label="asperate")
        # Null dimensions are NOT dropped solely for missing dimensions
        _, _, nodims = self._make_species_with_specimen(
            "PX-NULL", "Nullus one", validated=True, image_width=None, image_height=None, bbox=(0.1, 0.1, 0.5, 0.5),
        )
        self._add_trait("px-f-null", "PX-NULL", label="granulate")
        morph_game.clear_cache()
        eligible_ids = set(morph_game._eligible_beetles_qs().values_list("id", flat=True))
        self.assertTrue(morph_game.available())
        self.assertIn(crisp.id, eligible_ids)
        self.assertIn(nodims.id, eligible_ids)

    def test_identifiability_proof_gate_requires_curator_ai_or_player_proof(self):
        # Unproven ROI (validated image, unvalidated bbox, no review, no AI, no player checks) -> excluded
        _, _, unproven = self._make_unvalidated_roi_on_validated_image("PR-0", "Unprovenus zero")
        self._add_trait("pr-f0", "PR-0", label="smooth")
        LabelReview.objects.create(roi=unproven, decision=LabelReview.Decision.DISMISSED, reviewed_by=self.curator)
        ModelPrediction.objects.create(
            roi=unproven, valid_species_id="PR-0", confidence=0.50, model_name="ibbi-test", model_version="v1",
        )
        self._make_check_answer(self.other, unproven, idx=0, correct=True)  # Only 1 check (< 2)
        morph_game.clear_cache()
        self.assertFalse(morph_game.available())
        self.assertNotIn(unproven.id, list(morph_game._eligible_beetles_qs().values_list("id", flat=True)))

        # Proof A: accepted LabelReview admits unvalidated bbox
        _, _, proof_a = self._make_unvalidated_roi_on_validated_image("PR-A", "Reviewus alpha")
        self._add_trait("pr-fa", "PR-A", label="punctate")
        LabelReview.objects.create(roi=proof_a, decision=LabelReview.Decision.ACCEPTED, reviewed_by=self.curator)

        # Proof B: high-confidence ModelPrediction (>= 0.75) admits unvalidated bbox
        _, _, proof_b = self._make_unvalidated_roi_on_validated_image("PR-B", "Modelus beta")
        self._add_trait("pr-fb", "PR-B", label="asperate")
        ModelPrediction.objects.create(
            roi=proof_b, valid_species_id="PR-B", confidence=0.82, model_name="ibbi-test", model_version="v1",
        )

        # Proof C: Beetle Detective players achieved >= 70% accuracy across >= 2 checks (via correct=True or points > 0)
        _, _, proof_c_correct = self._make_unvalidated_roi_on_validated_image("PR-C1", "Playerus gamma")
        self._add_trait("pr-fc1", "PR-C1", label="granulate")
        self._make_check_answer(self.other, proof_c_correct, idx=10, correct=True)
        self._make_check_answer(self.other, proof_c_correct, idx=11, correct=True)

        _, _, proof_c_points = self._make_unvalidated_roi_on_validated_image("PR-C2", "Pointus delta")
        self._add_trait("pr-fc2", "PR-C2", label="rugose")
        self._make_check_answer(self.other, proof_c_points, idx=20, points=4.5)
        self._make_check_answer(self.other, proof_c_points, idx=21, points=3.0)

        morph_game.clear_cache()
        eligible_ids = set(morph_game._eligible_beetles_qs().values_list("id", flat=True))
        self.assertTrue(morph_game.available())
        self.assertNotIn(unproven.id, eligible_ids)
        self.assertIn(proof_a.id, eligible_ids)
        self.assertIn(proof_b.id, eligible_ids)
        self.assertIn(proof_c_correct.id, eligible_ids)
        self.assertIn(proof_c_points.id, eligible_ids)

    def test_quality_first_photo_selection_ranking(self):
        taxon = make_taxon(
            valid_species_id="RANK-1",
            scientific_name="Rankus maximus",
            subfamily="Testinae",
            tribe="Testini",
            genus="Rankus",
            species="maximus",
        )
        self._add_trait("rk-f1", "RANK-1", target="pronotum.sculpture", label="smooth", group="pronotum", region="thorax")

        def add_photo(*, aspect, w, h, multi):
            img = make_image(is_validated=True, image_width=w, image_height=h, image_has_multiple_individuals=multi)
            return make_beetle(
                image=img, taxon=taxon, bbox=None, bbox_is_validated=True, aspect=aspect,
                bbox_x=0.1, bbox_y=0.1, bbox_width=0.5, bbox_height=0.5,
            )

        # 0. A ventral photo hides pronotum and MUST be skipped even with 3 quality proofs
        b_ventral_proof3 = add_photo(aspect="ventral", w=2000, h=2000, multi=False)
        ModelPrediction.objects.create(
            roi=b_ventral_proof3, valid_species_id="RANK-1", confidence=0.95, model_name="ibbi-test", model_version="v1",
        )
        self._make_check_answer(self.other, b_ventral_proof3, idx=100, correct=True)
        self._make_check_answer(self.other, b_ventral_proof3, idx=101, correct=True)

        b_proof1_best_rest = add_photo(aspect="dorsal", w=2000, h=2000, multi=False)
        morph_game.clear_cache()
        row0 = morph_game.next_question(self.player, submode="locate", region="thorax")
        self.assertEqual(row0.beetle_id, str(b_proof1_best_rest.id))
        row0.delete()
        b_ventral_proof3.delete()

        # 1. Among angle-compatible views, higher proof count beats better angle, higher resolution, and single-beetle status
        b_proof3 = add_photo(aspect="lateral", w=400, h=400, multi=True)
        ModelPrediction.objects.create(
            roi=b_proof3, valid_species_id="RANK-1", confidence=0.92, model_name="ibbi-test", model_version="v1",
        )
        self._make_check_answer(self.other, b_proof3, idx=1, correct=True)
        self._make_check_answer(self.other, b_proof3, idx=2, correct=True)
        morph_game.clear_cache()

        row1 = morph_game.next_question(self.player, submode="locate", region="thorax")
        self.assertEqual(row1.beetle_id, str(b_proof3.id))
        row1.delete()
        b_proof3.delete()

        # 2. Equal proof count -> better angle match (dorsal for pronotum) beats lateral with higher resolution
        b_dorsal_small = add_photo(aspect="dorsal", w=400, h=400, multi=True)
        b_lateral_huge = add_photo(aspect="lateral", w=3000, h=3000, multi=False)
        b_proof1_best_rest.delete()
        morph_game.clear_cache()
        row2 = morph_game.next_question(self.player, submode="locate", region="thorax")
        self.assertEqual(row2.beetle_id, str(b_dorsal_small.id))
        row2.delete()
        b_lateral_huge.delete()

        # 3. Equal proof count & angle -> higher crop pixel resolution beats single-beetle status
        b_dorsal_sharp_multi = add_photo(aspect="dorsal", w=1600, h=1200, multi=True)
        row3 = morph_game.next_question(self.player, submode="locate", region="thorax")
        self.assertEqual(row3.beetle_id, str(b_dorsal_sharp_multi.id))
        row3.delete()
        b_dorsal_small.delete()

        # 4. Equal proof count, angle, & crop resolution -> single-beetle photo wins over multi-beetle
        b_dorsal_sharp_single = add_photo(aspect="dorsal", w=1600, h=1200, multi=False)
        row4 = morph_game.next_question(self.player, submode="locate", region="thorax")
        self.assertEqual(row4.beetle_id, str(b_dorsal_sharp_single.id))

    def test_report_image_endpoint_rules_auto_skip_and_exclusion(self):
        self._seed_four_species()
        self.client.force_login(self.player)

        # Fetch an unanswered Locate & Check question
        res_next = self.client.post(reverse("morph_game_next"), {"submode": "locate", "region": "thorax"})
        self.assertEqual(res_next.status_code, 200)
        self.assertIn('data-testid="mg-report-photo-btn"', res_next.json()["card"])
        self.assertIn('data-answered="0"', res_next.json()["card"])

        pending = MorphGameAnswer.objects.filter(player=self.player, choice="").first()
        self.assertIsNotNone(pending)
        reported_roi_id = pending.beetle_id

        # Before answering: wrong_label MUST be refused (400)
        res_bad_reason = self.client.post(
            reverse("morph_game_report_image"),
            {"id": str(pending.pk), "slot": "0", "reason": "wrong_label", "note": "Guess"},
        )
        self.assertEqual(res_bad_reason.status_code, 400)
        self.assertFalse(GameReport.objects.filter(roi_id=reported_roi_id).exists())

        # Another player cannot report someone else's question row (404)
        self.client.force_login(self.other)
        res_other = self.client.post(
            reverse("morph_game_report_image"),
            {"id": str(pending.pk), "slot": "0", "reason": "bad_image"},
        )
        self.assertEqual(res_other.status_code, 404)
        self.client.force_login(self.player)

        # Valid pre-answer photo flag creates OPEN GameReport, auto-skips row, returns fresh card, excludes ROI
        res_flag = self.client.post(
            reverse("morph_game_report_image"),
            {"id": str(pending.pk), "slot": "0", "reason": "bad_image", "note": "Too blurry"},
        )
        self.assertEqual(res_flag.status_code, 200)
        body = res_flag.json()
        self.assertTrue(body["ok"])
        self.assertTrue(body["reported"])
        self.assertTrue(body["advance"])
        self.assertIn("card", body)

        rep = GameReport.objects.get(roi_id=reported_roi_id, reporter=self.player)
        self.assertEqual(rep.status, GameReport.Status.OPEN)
        self.assertEqual(rep.reason, GameReport.Reason.BAD_IMAGE)
        self.assertEqual(rep.note, "Too blurry")

        pending.refresh_from_db()
        self.assertEqual(pending.choice, MorphGameAnswer.Choice.SKIP)
        self.assertEqual(pending.points, 0.0)
        self.assertNotIn(rep.roi_id, list(morph_game._eligible_beetles_qs().values_list("id", flat=True)))

        # The new pending question served after auto-skip must NOT reuse the reported ROI
        new_pending = MorphGameAnswer.objects.filter(player=self.player, choice="").first()
        self.assertIsNotNone(new_pending)
        self.assertNotEqual(new_pending.beetle_id, reported_roi_id)

        # After answering: wrong_label IS allowed (200) and does NOT advance away from the result card
        res_ans = self.client.post(
            reverse("morph_game_answer"),
            {"id": str(new_pending.pk), "pick": "not_visible"},
        )
        self.assertEqual(res_ans.status_code, 200)
        self.assertIn('data-testid="mg-report-photo-btn"', res_ans.json()["card"])
        self.assertIn('data-answered="1"', res_ans.json()["card"])

        res_post_flag = self.client.post(
            reverse("morph_game_report_image"),
            json.dumps({"id": new_pending.pk, "slot": 0, "reason": "wrong_label", "note": "Wrong species"}),
            content_type="application/json",
        )
        self.assertEqual(res_post_flag.status_code, 200)
        post_body = res_post_flag.json()
        self.assertTrue(post_body["ok"])
        self.assertTrue(post_body["reported"])
        self.assertFalse(post_body["advance"])
        self.assertEqual(post_body["slot"], 0)

        rep2 = GameReport.objects.get(roi_id=new_pending.beetle_id, reporter=self.player)
        self.assertEqual(rep2.status, GameReport.Status.OPEN)
        self.assertEqual(rep2.reason, GameReport.Reason.WRONG_LABEL)
        self.assertEqual(rep2.note, "Wrong species")

    def test_report_image_match_beetle_slots_ui_and_permissions(self):
        self._seed_four_species()
        # Add 5th & 6th species so Match the Beetle still has 4 eligible species even after flagging 2 tiles
        self._make_species_with_specimen("M-5", "Alterus epsilon", tribe="Alterini", genus="Alterus", aspect="dorsal")
        self._add_trait("mf-p-5", "M-5", target="pronotum.sculpture", label="reticulate",
                        group="pronotum", region="thorax", aspect="sculpture")
        self._make_species_with_specimen("M-6", "Alterus zeta", tribe="Alterini", genus="Alterus", aspect="dorsal")
        self._add_trait("mf-p-6", "M-6", target="pronotum.sculpture", label="striate",
                        group="pronotum", region="thorax", aspect="sculpture")
        morph_game.clear_cache()
        self.client.force_login(self.player)

        # Main page renders the standardized Flag photo dialog
        res_page = self.client.get(reverse("morph_game"))
        self.assertEqual(res_page.status_code, 200)
        self.assertContains(res_page, 'data-testid="flag-roi-dialog"')
        self.assertContains(res_page, reverse("morph_game_report_image"))
        self.assertContains(res_page, "data-review-only")

        # Match the Beetle question renders 4 tile Flag buttons
        res_match = self.client.post(reverse("morph_game_next"), {"submode": "match", "region": "thorax"})
        self.assertEqual(res_match.status_code, 200)
        self.assertEqual(res_match.json()["card"].count('data-testid="mg-report-tile-btn"'), 4)

        pending = MorphGameAnswer.objects.filter(
            player=self.player, format=MorphGameAnswer.Format.MATCH_BEETLE, body_region="thorax", choice="",
        ).latest("pk")
        self.assertIsNotNone(pending)
        slot2_roi_id = pending.shown["slots"][2]["beetle_id"]

        # Invalid slot returns 400
        res_bad_slot = self.client.post(
            reverse("morph_game_report_image"),
            {"id": str(pending.pk), "slot": "9", "reason": "bad_box"},
        )
        self.assertEqual(res_bad_slot.status_code, 400)

        # Flagging 1 of 4 tiles keeps the player on the grid with that tile greyed out (matching Classic grid flagging)
        res_slot2 = self.client.post(
            reverse("morph_game_report_image"),
            {"id": str(pending.pk), "slot": "2", "reason": "bad_box", "note": "Cuts off head"},
        )
        self.assertEqual(res_slot2.status_code, 200)
        slot2_body = res_slot2.json()
        self.assertFalse(slot2_body["advance"])
        self.assertEqual(slot2_body["slot"], 2)
        self.assertEqual(slot2_body["flagged_slots"], [2])
        self.assertTrue(
            GameReport.objects.filter(
                roi_id=slot2_roi_id,
                reporter=self.player,
                reason=GameReport.Reason.BAD_BOX,
                status=GameReport.Status.OPEN,
            ).exists()
        )

        # Flagging a 2nd tile (>= half of the 4-tile grid) auto-skips cleanly and returns live stats + progress
        slot3_roi_id = pending.shown["slots"][3]["beetle_id"]
        res_slot3 = self.client.post(
            reverse("morph_game_report_image"),
            {"id": str(pending.pk), "slot": "3", "reason": "bad_box", "note": "Blurry"},
        )
        self.assertEqual(res_slot3.status_code, 200)
        slot3_body = res_slot3.json()
        self.assertTrue(slot3_body["advance"])
        self.assertIn("stats", slot3_body)
        self.assertIn("progress", slot3_body)
        self.assertTrue(
            GameReport.objects.filter(
                roi_id=slot3_roi_id,
                reporter=self.player,
                reason=GameReport.Reason.BAD_BOX,
                status=GameReport.Status.OPEN,
            ).exists()
        )

        # Answering the next Match the Beetle card renders 4 result-screen tile Flag buttons (data-answered="1")
        pending2 = MorphGameAnswer.objects.filter(
            player=self.player, format=MorphGameAnswer.Format.MATCH_BEETLE, body_region="thorax", choice="",
        ).latest("pk")
        self.assertIsNotNone(pending2)
        res_match_ans = self.client.post(
            reverse("morph_game_answer"),
            {"id": str(pending2.pk), "pick": "slot:0"},
        )
        self.assertEqual(res_match_ans.status_code, 200)
        result_card = res_match_ans.json()["card"]
        self.assertEqual(result_card.count('data-testid="mg-report-tile-btn"'), 4)
        self.assertIn('data-answered="1"', result_card)

        slot1_roi_id = pending2.shown["slots"][1]["beetle_id"]
        res_result_flag = self.client.post(
            reverse("morph_game_report_image"),
            {"id": str(pending2.pk), "slot": "1", "reason": "wrong_label", "note": "Different genus"},
        )
        self.assertEqual(res_result_flag.status_code, 200)
        self.assertFalse(res_result_flag.json()["advance"])
        self.assertEqual(res_result_flag.json()["slot"], 1)
        self.assertTrue(
            GameReport.objects.filter(
                roi_id=slot1_roi_id,
                reporter=self.player,
                reason=GameReport.Reason.WRONG_LABEL,
                status=GameReport.Status.OPEN,
            ).exists()
        )

        # Revoking GAME_FLAG blocks POST /game/morphology/report-image/ (403) and hides flag UI controls
        access_switches.set_person(
            self.player, {areas.GAME_FLAG: access_switches.TAKEN}, self.curator, access_switches.ACCOUNT,
        )
        res_denied = self.client.post(
            reverse("morph_game_report_image"),
            {"id": str(pending2.pk), "slot": "0", "reason": "bad_image"},
        )
        self.assertEqual(res_denied.status_code, 403)

        res_page_no_flag = self.client.get(reverse("morph_game"))
        self.assertEqual(res_page_no_flag.status_code, 200)
        self.assertNotContains(res_page_no_flag, 'data-testid="flag-roi-dialog"')

        res_card_no_flag = self.client.post(reverse("morph_game_next"), {"submode": "locate", "region": "thorax"})
        self.assertEqual(res_card_no_flag.status_code, 200)
        self.assertNotIn('data-testid="mg-report-photo-btn"', res_card_no_flag.json()["card"])

    @override_settings(GAME_MORPH_PIN_REVIEW_SHARE=0.0)
    def test_single_step_pin_submission_and_no_step2_or_binary_verify(self):
        _, _, beetle = self._make_species_with_specimen("PIN-1", "Pinnus alpha", validated=True)
        self._add_trait(
            "pin-f1", "PIN-1", target="elytral_declivity.slope", label="steep",
            group="elytral declivity", region="elytra", aspect="slope",
        )
        morph_game.clear_cache()
        self.client.force_login(self.player)

        res_next = self.client.post(reverse("morph_game_next"), {"submode": "locate", "region": "elytra"})
        self.assertEqual(res_next.status_code, 200)
        card = res_next.json()["card"]

        # Clean single-step Locate prompt with indefinite article ("an elytral declivity"), zero Step 2 / binary verify
        self.assertIn("Tap/click an", card)
        self.assertIn('data-testid="mg-pin-prompt"', card)
        self.assertIn('name="pick" value="pin"', card)
        self.assertIn('data-testid="mg-not-visible"', card)
        self.assertIn('data-testid="mg-skip"', card)
        for forbidden in ("Step 1", "Step 2", "Does the photo show:", "Does this beetle show:", "Yes, matches photo"):
            self.assertNotIn(forbidden, card)

        # Submitting a pin directly with pick="pin" records Choice.MATCH and updates MorphPartConsensus
        pending = MorphGameAnswer.objects.filter(player=self.player, choice="").first()
        self.assertIsNotNone(pending)
        res_pin = self.client.post(
            reverse("morph_game_answer"),
            {"id": str(pending.pk), "pick": "pin", "pin_x": "0.52", "pin_y": "0.68"},
        )
        self.assertEqual(res_pin.status_code, 200)
        result_card = res_pin.json()["card"]
        self.assertIn('data-testid="mg-result"', result_card)
        self.assertIn('data-testid="mg-reset-zoom"', result_card)

        pending.refresh_from_db()
        self.assertEqual(pending.choice, MorphGameAnswer.Choice.MATCH)
        self.assertIsNone(pending.right)
        self.assertAlmostEqual(pending.pin_x, 0.52, places=4)
        self.assertAlmostEqual(pending.pin_y, 0.68, places=4)
        self.assertEqual(pending.points, 3.0)  # elytral declivity is a medium part (1.0x -> +3.0 open pin)
        cons = MorphPartConsensus.objects.get(beetle_id=str(beetle.id), body_part="elytral declivity")
        self.assertEqual(cons.n_pins, 1)

        # Even with a settled gold pin and NO contrasting MCQ decoys, never fall back to binary verify!
        MorphPartConsensus.objects.update_or_create(
            beetle_id=str(beetle.id),
            body_part="elytral declivity",
            defaults={
                "subject": "species:PIN-1",
                "body_region": "elytra",
                "x": 0.50,
                "y": 0.70,
                "spread": 0.0,
                "not_visible": False,
                "curator_verified": True,
                "curator": self.curator,
                "settled": True,
            },
        )
        with mock.patch("beetlesgallery.beetles_app.morph_game.random.random", return_value=0.95):
            row_check = morph_game.next_question(self.other, submode="locate", region="elytra")
        self.assertIsNotNone(row_check)
        self.assertTrue(row_check.pin_check)
        self.assertTrue(row_check.shown["needs_pin"])
        self.assertEqual(row_check.shown["mode"], "pin")

        # Direct pin submission with empty pick="" also works and scores gold pin miss accurately (-5.0 on medium declivity)
        miss_row, fresh = morph_game.answer(self.other, row_check.pk, "", pin_x=0.05, pin_y=0.05)
        self.assertTrue(fresh)
        self.assertEqual(miss_row.choice, MorphGameAnswer.Choice.MATCH)
        self.assertFalse(miss_row.pin_hit)
        self.assertEqual(miss_row.points, -5.0)
        # MorphGamePlayer.points is clamped to >= 0.0 matching PlayerScore
        self.assertEqual(MorphGamePlayer.objects.get(pk=self.other.pk).points, 0.0)

        # Gold pin check hit earns +5.0 with right=True, pin_hit=True on medium declivity
        u_hit = User.objects.create_user("morph_hit_user", password="pw")
        row_hit = morph_game.next_question(u_hit, submode="locate", region="elytra")
        hit_ans, _ = morph_game.answer(u_hit, row_hit.pk, "pin", pin_x=0.51, pin_y=0.69)
        self.assertTrue(hit_ans.right)
        self.assertTrue(hit_ans.pin_hit)
        self.assertEqual(hit_ans.points, 5.0)

        # Not visible in this photo still works cleanly on pin-only questions
        u3 = User.objects.create_user("morph_nv_user", password="pw")
        row_nv = morph_game.next_question(u3, submode="locate", region="elytra")
        nv_ans, _ = morph_game.answer(u3, row_nv.pk, "not_visible")
        self.assertEqual(nv_ans.choice, MorphGameAnswer.Choice.NOT_VISIBLE)
        self.assertEqual(nv_ans.points, 0.0)

    @override_settings(GAME_MORPH_PIN_REVIEW_SHARE=0.0)
    def test_on_demand_term_definitions_modal_and_zero_inline_definitions(self):
        self._seed_four_species()
        self.client.force_login(self.player)

        # Main page includes the standardized hidden-by-default Morphology terms dialog
        res_page = self.client.get(reverse("morph_game"))
        self.assertEqual(res_page.status_code, 200)
        self.assertContains(res_page, 'data-testid="mg-term-dialog"')
        self.assertContains(res_page, 'data-testid="mg-term-list"')

        def extract_terms_and_visible_html(html):
            match = re.search(r'<script id="mg-card-terms" type="application/json">(.*?)</script>', html, re.S)
            self.assertIsNotNone(match, "Expected embedded JSON terms payload on card")
            terms_data = json.loads(match.group(1))
            visible_html = html[:match.start()] + html[match.end():]
            return terms_data, visible_html

        # Main page info modal includes keyboard shortcuts guide with zero em-dashes
        self.assertContains(res_page, 'data-testid="mg-info-shortcuts"')
        self.assertNotContains(res_page, "&mdash;")
        self.assertNotContains(res_page, "\u2014")

        # Locate question card: clickable term word opens definitions modal (redundant inline info icon removed)
        res_loc = self.client.post(reverse("morph_game_next"), {"submode": "locate", "region": "thorax"})
        self.assertEqual(res_loc.status_code, 200)
        loc_html = res_loc.json()["card"]
        self.assertIn("Tap/click a", loc_html)
        self.assertIn('data-testid="mg-term-word"', loc_html)
        self.assertIn('title="Click for morphology definition (I)"', loc_html)
        self.assertNotIn('data-testid="mg-term-info-btn"', loc_html)
        self.assertIn("data-mg-terms-open", loc_html)
        for cap in ('<kbd class="kbd" aria-hidden="true">Enter</kbd>', '<kbd class="kbd" aria-hidden="true">N</kbd>', '<kbd class="kbd" aria-hidden="true">X</kbd>'):
            self.assertIn(cap, loc_html)
        for photo_cap in ('<kbd class="kbd" aria-hidden="true">L</kbd>', '<kbd class="kbd" aria-hidden="true">Q</kbd>', '<kbd class="kbd" aria-hidden="true">R</kbd>'):
            self.assertNotIn(photo_cap, loc_html)
        loc_terms, loc_visible = extract_terms_and_visible_html(loc_html)
        self.assertTrue(any(t["term"] == "Pronotum" for t in loc_terms))
        for entry in loc_terms:
            self.assertNotIn("\u2014", entry["definition"])
            self.assertNotIn(" \u2013 ", entry["definition"])
            self.assertNotIn(entry["definition"], loc_visible)

        # Match the Beetle question card + Result card also expose on-demand terms & desktop .kbd caps cleanly
        res_match = self.client.post(reverse("morph_game_next"), {"submode": "match", "region": "thorax"})
        self.assertEqual(res_match.status_code, 200)
        match_html = res_match.json()["card"]
        self.assertIn('data-testid="mg-term-word"', match_html)
        self.assertNotIn('data-testid="mg-term-info-btn"', match_html)
        for digit in ("1", "2", "3", "4", "0"):
            self.assertNotIn(f'<kbd class="kbd" aria-hidden="true">{digit}</kbd>', match_html)
        for cap in ('<kbd class="kbd" aria-hidden="true">Enter</kbd>', '<kbd class="kbd" aria-hidden="true">X</kbd>'):
            self.assertIn(cap, match_html)
        match_terms, match_visible = extract_terms_and_visible_html(match_html)
        self.assertTrue(any(t["term"] == "Pronotum" for t in match_terms))
        for entry in match_terms:
            self.assertNotIn("\u2014", entry["definition"])
            self.assertNotIn(entry["definition"], match_visible)

        pending = MorphGameAnswer.objects.filter(
            player=self.player, format=MorphGameAnswer.Format.MATCH_BEETLE, body_region="thorax", choice="",
        ).latest("pk")
        res_ans = self.client.post(reverse("morph_game_answer"), {"id": str(pending.pk), "pick": "slot:0"})
        self.assertEqual(res_ans.status_code, 200)
        ans_html = res_ans.json()["card"]
        self.assertIn('data-testid="mg-term-word"', ans_html)
        self.assertNotIn('data-testid="mg-term-info-btn"', ans_html)
        self.assertIn('<kbd class="kbd" aria-hidden="true">Enter</kbd>', ans_html)
        ans_terms, ans_visible = extract_terms_and_visible_html(ans_html)
        self.assertTrue(len(ans_terms) >= 1)
        for entry in ans_terms:
            self.assertNotIn("\u2014", entry["definition"])
            self.assertNotIn(entry["definition"], ans_visible)

        # Glossary definitions containing em-dashes in knowledge.py (e.g. suture, relief) are normalized cleanly
        cleaned_terms = morph_game._question_terms("suture", "relief")
        self.assertTrue(len(cleaned_terms) >= 2)
        for entry in cleaned_terms:
            self.assertNotIn("\u2014", entry["definition"])
            self.assertNotIn(" \u2013 ", entry["definition"])

    @override_settings(GAME_MORPH_PIN_REVIEW_SHARE=0.0)
    def test_unsettled_open_pins_on_sure_facts_never_grant_proven_status(self):
        """Regression test (C1): 5 random pins on unsettled SURE photos must never grant proof or proven=True."""
        for idx in range(5):
            sid = f"SURE-{idx}"
            self._make_species_with_specimen(sid, f"Surus species{idx}", validated=True)
            self._add_trait(
                f"sure-f-{idx}", sid, target="pronotum.sculpture", label="smooth",
                group="pronotum", region="thorax", level="high",
            )
        morph_game.clear_cache()

        for idx in range(5):
            row = morph_game.next_question(self.player, submode="locate", region="thorax")
            self.assertIsNotNone(row)
            self.assertEqual(row.kind, MorphGameAnswer.Kind.SURE)
            self.assertFalse(row.pin_check)
            self.assertEqual(row.shown["mode"], "pin")

            ans, fresh = morph_game.answer(self.player, row.pk, "pin", pin_x=0.1 + 0.1 * idx, pin_y=0.2)
            self.assertTrue(fresh)
            self.assertEqual(ans.choice, MorphGameAnswer.Choice.MATCH)
            self.assertIsNone(ans.right)
            self.assertEqual(ans.points, 2.0)  # pronotum is a large part (0.7x -> +2.0 open pin)
            self.assertIsNone(scores.row_proof(ans))

        mp = MorphGamePlayer.objects.get(pk=self.player.pk)
        self.assertEqual(mp.answers, 5)
        self.assertEqual(mp.pins, 5)
        self.assertEqual(mp.checks, 0)
        self.assertEqual(mp.checks_right, 0)
        self.assertFalse(mp.proven)
        self.assertEqual(mp.points, 10.0)

    def test_focus_group_not_truncated_and_rank_gate_enforced(self):
        """Regression tests (C3 + M4): rank unlock gate is enforced on POST, and focused taxa are never truncated."""
        self._seed_four_species()
        self.client.force_login(self.player)

        # Level 1 player does NOT have FOCUS_GENUS unlocked: posting group=genus:Alterus must be rejected
        res_locked = self.client.post(
            reverse("morph_game_next"),
            {"submode": "locate", "region": "thorax", "group": "genus:Alterus"},
        )
        self.assertEqual(res_locked.status_code, 200)
        self.assertEqual(self.client.session.get(morph_game_views.GROUP_KEY, ""), "")
        self.assertFalse(GamePreference.objects.filter(player=self.player, focus_value="Alterus").exists())

        # Focus filter runs BEFORE batch sampling: even with TARGET_SPECIES_BATCH=1, genus:Alterus is always served
        with mock.patch.object(morph_game, "TARGET_SPECIES_BATCH", 1):
            row = morph_game.next_question(self.player, submode="locate", region="thorax", group="genus:Alterus")
        self.assertIsNotNone(row)
        self.assertEqual(row.subject, "species:M-4")

        # When the player has unlocked FOCUS_GENUS, posting group=genus:Alterus persists and serves only Alterus
        fake_info = game_levels.for_player(self.player)
        fake_info["perks"] = set(fake_info["perks"]) | {game_levels.FOCUS_PERK["genus"]}
        with mock.patch("beetlesgallery.beetles_app.morph_game_views.game_levels.for_player", return_value=fake_info):
            res_ok = self.client.post(
                reverse("morph_game_next"),
                {"submode": "locate", "region": "thorax", "group": "genus:Alterus"},
            )
        self.assertEqual(res_ok.status_code, 200)
        self.assertEqual(res_ok.json()["focus_label"], "Pronotum & thorax · Alterus")
        self.assertEqual(self.client.session.get(morph_game_views.GROUP_KEY), "genus:Alterus")
        self.assertTrue(GamePreference.objects.filter(player=self.player, focus_rank="genus", focus_value="Alterus").exists())

    def test_defensive_morphology_level_gate_when_perk_present(self):
        """Morpho Locate is open from Level 1; Morpho Pair (Level 3) redirects GET to game_unlocks and returns 403 on POST."""
        self._seed_four_species()
        GamePreference.objects.filter(player=self.player).update(kept_perks=[], granted_perks=[])
        self.client.force_login(self.player)

        with mock.patch.object(game_levels, "MORPH_PAIR", "morphology", create=True):
            # Morpho Locate is available at Level 1 (both /game/morphology/ and /game/morphology/locate/)
            res_base = self.client.get(reverse("morph_game"))
            self.assertEqual(res_base.status_code, 200)
            self.assertEqual(res_base.context["submode"], "locate")
            res_loc_post = self.client.post(reverse("morph_game_next"), {"submode": "locate"})
            self.assertEqual(res_loc_post.status_code, 200)

            # Morpho Pair is gated behind Level 3 perk
            res_pair_get = self.client.get(reverse("morph_pair_game"))
            self.assertEqual(res_pair_get.status_code, 302)
            self.assertEqual(res_pair_get["Location"], reverse("game_unlocks"))

            res_pair_q = self.client.get(f"{reverse('morph_game')}?submode=pair")
            self.assertEqual(res_pair_q.status_code, 302)
            self.assertEqual(res_pair_q["Location"], reverse("game_unlocks"))

            res_pair_next = self.client.post(reverse("morph_game_next"), {"submode": "match"})
            self.assertEqual(res_pair_next.status_code, 403)

            # A pre-existing MATCH_BEETLE row cannot be answered, flagged, or reported while locked
            pair_row = morph_game.next_question(self.player, submode="match")
            self.assertIsNotNone(pair_row)
            for url_name, payload in (
                ("morph_game_answer", {"id": str(pair_row.pk), "pick": "skip"}),
                ("morph_game_flag", {"id": str(pair_row.pk), "reason": "doubtful"}),
                ("morph_game_report_image", {"id": str(pair_row.pk), "slot": "0", "reason": "bad_image"}),
            ):
                res_post = self.client.post(reverse(url_name), payload)
                self.assertEqual(res_post.status_code, 403, f"Expected 403 on {url_name} while Morpho Pair is locked")

    def test_trait_title_avoids_double_colons(self):
        cleaned = morph_game._trait_title(
            "elytral declivity",
            "elytral declivity: teeth and denticles attachment",
            "fused",
        )
        self.assertEqual(cleaned.count(":"), 1)
        self.assertEqual(cleaned, "Elytral declivity teeth and denticles attachment: fused")

    def test_fullscreen_shell_mode_order_orientation_prefetch_history_and_visual_guards(self):
        self.client.force_login(self.player)

        # Mode toolbar stays visible even when Morphology has zero eligible photos yet
        res_empty = self.client.get(reverse("morph_game"))
        self.assertEqual(res_empty.status_code, 200)
        self.assertContains(res_empty, 'data-testid="mg-toolbar"')
        self.assertContains(res_empty, 'data-testid="mg-nothing"')

        # Curator seed route is completely removed (404)
        self.assertEqual(self.client.get("/game/morphology/seed/").status_code, 404)

        # With eligible photos + Fact Check + Orientation active: Orientation first, Morphology before Fact Check, zero Seed pins
        self._seed_four_species()
        with mock.patch.object(morph_game_views, "_orient_nav_context", return_value=("/game/orientation/", True)), \
             mock.patch.object(morph_game_views.fact_game, "available", return_value=True):
            res_full = self.client.get(reverse("morph_game"))
        self.assertEqual(res_full.status_code, 200)
        html = res_full.content.decode("utf-8")
        self.assertNotIn("Seed pins", html)
        self.assertNotIn("mg-seed-link", html)
        self.assertIn('data-testid="game-mode-picker"', html)
        idx_orient = html.index('data-testid="gmp-item-orient"')
        idx_locate = html.index('data-testid="gmp-item-morph_locate"')
        idx_fact = html.index('data-testid="gmp-item-source"')
        idx_pair = html.index('data-testid="gmp-item-morph_pair"')
        self.assertLess(idx_orient, idx_locate)
        self.assertLess(idx_locate, idx_fact)
        self.assertLess(idx_fact, idx_pair)

        # Stats partial inside #progress-pop uses Verified checks + pts labels
        row = MorphGameAnswer.objects.filter(player=self.player, choice="").latest("pk")
        if row.format == MorphGameAnswer.Format.CHECK_PHOTO:
            if row.shown.get("mode") == "pin_review":
                morph_game.answer(self.player, row.pk, "pin_slot:0")
            else:
                morph_game.answer(self.player, row.pk, "pin", pin_x=0.5, pin_y=0.5)
        else:
            morph_game.answer(self.player, row.pk, "slot:0")
        res_stats = self.client.get(reverse("morph_game"))
        stats_html = res_stats.content.decode("utf-8")
        self.assertIn("Verified checks", stats_html)
        self.assertIn("pts", stats_html)
        self.assertIn("1 today &middot; goal 20", stats_html)

        # Static guards on JS, CSS, and templates for prefetch, pan/zoom, keyboard shortcuts, and visual parity
        root = Path(__file__).resolve().parents[1]
        js_src = (root / "static" / "js" / "morph_game.js").read_text(encoding="utf-8")
        css_src = (root / "static" / "css" / "morph_game.css").read_text(encoding="utf-8")
        for token in (
            "prefetchNext", "consumeNext", "clearPrefetch", "AbortController", "loadDecoded",
            "MASH_GUARD_MS", "makeZoomable", "updateProgressBar", "setButtonBusy",
            "scrollIntoView", "HAS_KEYBOARD", "GameProgressPopover", "Level ",
        ):
            self.assertIn(token, js_src)
        self.assertIn('\\u00b7 Level "', js_src)
        self.assertNotIn('\\u00b7 L"', js_src)
        for token in (
            "body.consent-showing #morph-game",
            ".mg-match-toolbar .mg-light-panel",
            ".mg-match-canvas",
            ".mg-trait-chip-row",
            "scrollbar-width: none",
            "@media (min-width: 64rem)",
        ):
            self.assertIn(token, css_src)
        self.assertNotIn(".mg-view-pill", css_src)
        self.assertNotIn("\u2014", html)
        self.assertNotIn("&mdash;", html)


# ---------------------------------------------------------------------------
# Split Modes (Morphology Map / Morpho Pair), Orientation Filtering & Smart Negation
# ---------------------------------------------------------------------------
class MorphSplitOrientationAndNegationTests(MorphGameBase):
    def test_dedicated_locate_and_pair_routes_gating_labels_and_zero_orientation_pills(self):
        self._seed_four_species()

        # Level 1 player can open Morpho Locate directly, while Morpho Pair redirects to game_unlocks until Level 3
        GamePreference.objects.filter(player=self.player).update(kept_perks=[], granted_perks=[])
        self.client.force_login(self.player)
        with mock.patch.object(game_levels, "MORPH_PAIR", "morphology", create=True):
            res_locate_l1 = self.client.get(reverse("morph_locate_game"))
            self.assertEqual(res_locate_l1.status_code, 200)
            res_pair_locked = self.client.get(reverse("morph_pair_game"))
            self.assertEqual(res_pair_locked.status_code, 302)
            self.assertEqual(res_pair_locked["Location"], reverse("game_unlocks"))

        # Unlock Morphology and verify /game/morphology/locate/ serves Morphology Map with zero orientation pills
        GamePreference.objects.filter(player=self.player).update(kept_perks=["morphology"])
        res_loc = self.client.get(reverse("morph_locate_game"))
        self.assertEqual(res_loc.status_code, 200)
        self.assertEqual(res_loc.context["page_title"], "Morphology Map")
        self.assertEqual(res_loc.context["active_submode"], "locate")
        self.assertEqual(res_loc.context["submode"], "locate")
        loc_html = res_loc.content.decode("utf-8")
        loc_card = res_loc.context["initial_card"]
        self.assertIn('data-testid="mg-locate-card"', loc_card)
        self.assertNotIn("Morphology Map", loc_card)
        self.assertNotIn("Morpho Locate", loc_html)
        self.assertNotIn("mg-view-pill", loc_html)
        self.assertNotIn("Locate &amp; Check", loc_card)
        self.assertNotIn("Match the Beetle", loc_card)

        # Answering Morphology Map renders Morphology Map result card with zero orientation pills
        pending_loc = MorphGameAnswer.objects.filter(
            player=self.player, choice="", format=MorphGameAnswer.Format.CHECK_PHOTO,
        ).latest("pk")
        loc_payload = (
            {"id": str(pending_loc.pk), "pick": "pin_slot:0"}
            if pending_loc.shown.get("mode") == "pin_review"
            else {"id": str(pending_loc.pk), "pick": "pin", "pin_x": "0.5", "pin_y": "0.4"}
        )
        res_loc_ans = self.client.post(
            reverse("morph_game_answer"),
            loc_payload,
        )
        self.assertEqual(res_loc_ans.status_code, 200)
        loc_res_html = res_loc_ans.json()["card"]
        self.assertNotIn("Morphology Map", loc_res_html)
        self.assertNotIn("Morpho Locate", loc_res_html)
        self.assertNotIn("mg-view-pill", loc_res_html)

        # Dedicated /game/morphology/pair/ serves Morphology Picker with clean tile numbers and zero orientation pills
        res_pair = self.client.get(reverse("morph_pair_game"))
        self.assertEqual(res_pair.status_code, 200)
        self.assertEqual(res_pair.context["page_title"], "Morphology Picker")
        self.assertEqual(res_pair.context["active_submode"], "pair")
        self.assertEqual(res_pair.context["submode"], "match")
        pair_html = res_pair.content.decode("utf-8")
        pair_card = res_pair.context["initial_card"]
        self.assertIn('data-testid="mg-match-card"', pair_card)
        self.assertNotIn("Morphology Picker", pair_card)
        self.assertNotIn("mg-view-pill", pair_html)
        self.assertNotIn("Match the Beetle", pair_card)
        for digit in ("1", "2", "3", "4", "0"):
            self.assertNotIn(f'<kbd class="kbd" aria-hidden="true">{digit}</kbd>', pair_card)

        # Answering Morphology Picker renders Morphology Picker result card with zero orientation pills
        pending_pair = MorphGameAnswer.objects.filter(
            player=self.player, choice="", format=MorphGameAnswer.Format.MATCH_BEETLE,
        ).latest("pk")
        res_pair_ans = self.client.post(
            reverse("morph_game_answer"),
            {"id": str(pending_pair.pk), "pick": "slot:0"},
        )
        self.assertEqual(res_pair_ans.status_code, 200)
        pair_res_html = res_pair_ans.json()["card"]
        self.assertNotIn("Morphology Picker", pair_res_html)
        self.assertNotIn("mg-view-pill", pair_res_html)

        # Backward-compatible /game/morphology/?submode=pair|locate|match and POST submode=pair
        res_q_pair = self.client.get(reverse("morph_game"), {"submode": "pair"})
        self.assertEqual(res_q_pair.status_code, 200)
        self.assertEqual(res_q_pair.context["active_submode"], "pair")
        self.assertEqual(res_q_pair.context["page_title"], "Morphology Picker")
        self.assertIn('data-testid="mg-match-card"', res_q_pair.content.decode("utf-8"))

        res_q_loc = self.client.get(reverse("morph_game"), {"submode": "locate"})
        self.assertEqual(res_q_loc.status_code, 200)
        self.assertEqual(res_q_loc.context["active_submode"], "locate")
        self.assertEqual(res_q_loc.context["page_title"], "Morphology Map")
        self.assertIn('data-testid="mg-locate-card"', res_q_loc.content.decode("utf-8"))

        res_post_pair = self.client.post(reverse("morph_game_next"), {"submode": "pair", "region": "thorax"})
        self.assertEqual(res_post_pair.status_code, 200)
        self.assertIn('data-testid="mg-match-card"', res_post_pair.json()["card"])
        self.assertNotIn("mg-view-pill", res_post_pair.json()["card"])

    def test_orientation_filtering_blocks_hidden_views_in_locate_and_pair(self):
        # 1. Ventral-only photo with dorsal trait (elytral declivity) -> unavailable and not served
        tx1, _, b_ventral = self._make_species_with_specimen("ORI-1", "Orientus alpha", aspect="ventral")
        self._add_trait(
            "ori-decl-1", "ORI-1", target="elytral_declivity.slope", label="steep",
            group="elytral declivity", region="elytra", aspect="slope",
        )
        morph_game.clear_cache()
        self.assertFalse(morph_game.available())
        self.assertIsNone(morph_game.next_question(self.player, submode="locate", region="elytra"))

        # Adding a prosternum (ventral) trait IS compatible with the ventral photo, while dorsal photo is skipped!
        b_dorsal = make_beetle(
            image=make_image(is_validated=True, image_width=2400, image_height=2400),
            taxon=tx1, bbox=None, bbox_is_validated=True, aspect="dorsal",
            bbox_x=0.1, bbox_y=0.1, bbox_width=0.5, bbox_height=0.5,
        )
        self._add_trait(
            "ori-pros-1", "ORI-1", target="prosternum.process", label="broad",
            group="prosternum", region="thorax", aspect="process",
        )
        self._add_trait(
            "ori-vent-1", "ORI-1", target="abdomen.ventrites", label="punctate",
            group="ventrites", region="abdomen", aspect="sculpture",
        )
        self._add_trait(
            "ori-frons-1", "ORI-1", target="frons.surface", label="concave",
            group="frons", region="head", aspect="surface",
        )
        morph_game.clear_cache()
        self.assertTrue(morph_game.available())

        # Elytral declivity skips ventral and picks dorsal
        row_decl = morph_game.next_question(self.player, submode="locate", region="elytra")
        self.assertIsNotNone(row_decl)
        self.assertEqual(row_decl.beetle_id, str(b_dorsal.id))
        row_decl.delete()

        # Prosternum skips higher-res dorsal and picks ventral
        row_pros = morph_game.next_question(self.player, submode="locate", region="thorax")
        self.assertIsNotNone(row_pros)
        self.assertEqual(row_pros.beetle_id, str(b_ventral.id))
        row_pros.delete()

        # Ventrites skip dorsal and pick ventral
        row_vent = morph_game.next_question(self.player, submode="locate", region="legs")
        self.assertIsNotNone(row_vent)
        self.assertEqual(row_vent.beetle_id, str(b_ventral.id))
        row_vent.delete()

        # Frons skips dorsal (and posterior); give a frontal photo and verify it is picked over dorsal
        b_posterior = make_beetle(
            image=make_image(is_validated=True, image_width=2400, image_height=2400),
            taxon=tx1, bbox=None, bbox_is_validated=True, aspect="posterior",
            bbox_x=0.1, bbox_y=0.1, bbox_width=0.5, bbox_height=0.5,
        )
        b_frontal = make_beetle(
            image=make_image(is_validated=True, image_width=600, image_height=600),
            taxon=tx1, bbox=None, bbox_is_validated=True, aspect="frontal",
            bbox_x=0.1, bbox_y=0.1, bbox_width=0.5, bbox_height=0.5,
        )
        morph_game.clear_cache()
        row_frons = morph_game.next_question(self.player, submode="locate", region="head")
        self.assertIsNotNone(row_frons)
        self.assertEqual(row_frons.beetle_id, str(b_frontal.id))
        self.assertNotEqual(row_frons.beetle_id, str(b_dorsal.id))
        self.assertNotEqual(row_frons.beetle_id, str(b_posterior.id))
        row_frons.delete()

        # Unknown ("") orientation works as fallback when alone, and ranks below preferred orientation
        tx_unk, _, b_unk = self._make_species_with_specimen("ORI-UNK", "Orientus unknown", aspect="")
        self._add_trait(
            "ori-unk-1", "ORI-UNK", target="pronotum.shape", label="oval",
            group="pronotum", region="thorax", aspect="shape",
        )
        morph_game.clear_cache()
        row_unk = morph_game.next_question(self.player, submode="locate", region="thorax", group="species:ORI-UNK")
        self.assertIsNotNone(row_unk)
        self.assertEqual(row_unk.beetle_id, str(b_unk.id))
        row_unk.delete()

        b_unk_dorsal = make_beetle(
            image=make_image(is_validated=True, image_width=400, image_height=400),
            taxon=tx_unk, bbox=None, bbox_is_validated=True, aspect="dorsal",
            bbox_x=0.1, bbox_y=0.1, bbox_width=0.5, bbox_height=0.5,
        )
        morph_game.clear_cache()
        row_pref = morph_game.next_question(self.player, submode="locate", region="thorax", group="species:ORI-UNK")
        self.assertIsNotNone(row_pref)
        self.assertEqual(row_pref.beetle_id, str(b_unk_dorsal.id))
        row_pref.delete()

        # 2. Morpho Pair enforces orientation visibility on BOTH target AND all 3 distractors!
        for idx, (sid, state, orient) in enumerate((
            ("ORI-2", "gradual", "posterior"),
            ("ORI-3", "abrupt", "dorsal"),
            ("ORI-4", "vertical", "ventral"),  # ventral hides elytral declivity!
        ), start=2):
            self._make_species_with_specimen(sid, f"Orientus sp{idx}", aspect=orient)
            self._add_trait(
                f"ori-decl-{idx}", sid, target="elytral_declivity.slope", label=state,
                group="elytral declivity", region="elytra", aspect="slope",
            )
        morph_game.clear_cache()
        # Only 3 species have compatible declivity photos (ORI-1, ORI-2, ORI-3); ORI-4 is ventral-only -> cannot form 4-tile pair
        self.assertIsNone(morph_game.next_question(self.player, submode="pair", region="elytra"))

        # Give ORI-4 a posterior photo -> Morpho Pair now succeeds and ZERO slots use ventral or frontal photos!
        tx4 = self._make_species_with_specimen("ORI-4B", "Orientus sp4b", aspect="frontal")[0]
        self._add_trait(
            "ori-decl-4b", "ORI-4B", target="elytral_declivity.slope", label="oblique",
            group="elytral declivity", region="elytra", aspect="slope",
        )
        make_beetle(
            image=make_image(is_validated=True),
            taxon=tx4, bbox=None, bbox_is_validated=True, aspect="posterior",
            bbox_x=0.1, bbox_y=0.1, bbox_width=0.5, bbox_height=0.5,
        )
        morph_game.clear_cache()
        row_pair = morph_game.next_question(self.player, submode="pair", region="elytra")
        self.assertIsNotNone(row_pair)
        self.assertEqual(len(row_pair.shown["slots"]), 4)
        for slot in row_pair.shown["slots"]:
            self.assertFalse(
                rules.aspect_hides_part(slot["aspect"], "elytral declivity", "elytra"),
                f"Hidden orientation leaked into Morpho Pair slot: {slot}",
            )

    def test_negated_morphology_never_served_as_target_and_prioritized_only_for_matching_positive(self):
        # 1. Species with ONLY negated traits are never served (and available() is False)
        self._make_species_with_specimen("NEG-ONLY", "Negatus only", aspect="frontal")
        for idx, (lbl, asp) in enumerate((
            ("not concave", "surface"),
            ("non-carinate", "sculpture"),
            ("without spines", "armature"),
            ("absent", "presence"),
        ), start=1):
            self._add_trait(
                f"neg-only-{idx}", "NEG-ONLY", target=f"frons.c{idx}", label=lbl,
                group="frons", region="head", aspect=asp,
            )
        morph_game.clear_cache()
        self.assertFalse(morph_game.available())
        self.assertIsNone(morph_game.next_question(self.player, submode="locate", region="head"))
        self.assertIsNone(morph_game.next_question(self.player, submode="pair", region="head"))

        # "notched" is NOT negated and IS served normally
        self._make_species_with_specimen("NOTCH-1", "Notchus validus", aspect="dorsal")
        self._add_trait(
            "notch-f1", "NOTCH-1", target="pronotum.margin", label="notched",
            group="pronotum", region="thorax", aspect="margin",
        )
        morph_game.clear_cache()
        self.assertTrue(morph_game.available())
        row_notch = morph_game.next_question(self.player, submode="locate", region="thorax")
        self.assertIsNotNone(row_notch)
        self.assertEqual(row_notch.shown["recorded_state"], "notched")
        row_notch.delete()

        # 2. Smart Morpho Pair distractor ranking & unrelated-negation rejection
        specs = [
            ("NP-CONC", "Negpair concave", "concave"),
            ("NP-NOTCONC1", "Negpair notconc1", "not concave"),
            ("NP-NOTCONC2", "Negpair notconc2", "not concave"),
            ("NP-FLAT", "Negpair flat", "flat"),
            ("NP-CONV", "Negpair convex", "convex"),
            ("NP-SULC", "Negpair sulcate", "sulcate"),
            ("NP-NOTCONV", "Negpair notconv", "not convex"),
        ]
        beetles = {}
        for idx, (sid, name, state) in enumerate(specs, start=1):
            _, _, b = self._make_species_with_specimen(sid, name, aspect="frontal")
            beetles[sid] = b
            self._add_trait(
                f"np-f-{idx}", sid, target="frons.surface", label=state,
                group="frons", region="head", aspect="surface",
            )
        morph_game.clear_cache()

        # Asking for "concave": BOTH "not concave" species MUST rank first among the 3 distractors,
        # and "not convex" (unrelated negation) MUST NEVER be chosen as a distractor!
        row_conc = morph_game.next_question(self.player, submode="pair", region="head", group="species:NP-CONC")
        self.assertIsNotNone(row_conc)
        self.assertEqual(row_conc.shown["recorded_state"], "concave")
        decoy_sps = {
            s["species_id"] for idx, s in enumerate(row_conc.shown["slots"])
            if idx != row_conc.shown["target_slot"]
        }
        self.assertEqual(len(decoy_sps), 3)
        self.assertIn("NP-NOTCONC1", decoy_sps)
        self.assertIn("NP-NOTCONC2", decoy_sps)
        self.assertNotIn("NP-NOTCONV", decoy_sps)
        row_conc.delete()

        # Asking for "flat": neither "not concave" NOR "not convex" may be used as a false distractor!
        row_flat = morph_game.next_question(self.player, submode="pair", region="head", group="species:NP-FLAT")
        self.assertIsNotNone(row_flat)
        self.assertEqual(row_flat.shown["recorded_state"], "flat")
        flat_decoy_sps = {
            s["species_id"] for idx, s in enumerate(row_flat.shown["slots"])
            if idx != row_flat.shown["target_slot"]
        }
        self.assertEqual(flat_decoy_sps, {"NP-CONC", "NP-CONV", "NP-SULC"})
        self.assertNotIn("NP-NOTCONC1", flat_decoy_sps)
        self.assertNotIn("NP-NOTCONC2", flat_decoy_sps)
        self.assertNotIn("NP-NOTCONV", flat_decoy_sps)
        row_flat.delete()

        # Asking for "convex": "not convex" IS prioritized first; "not concave" is NEVER used!
        row_conv = morph_game.next_question(self.player, submode="pair", region="head", group="species:NP-CONV")
        self.assertIsNotNone(row_conv)
        self.assertEqual(row_conv.shown["recorded_state"], "convex")
        conv_decoy_sps = {
            s["species_id"] for idx, s in enumerate(row_conv.shown["slots"])
            if idx != row_conv.shown["target_slot"]
        }
        self.assertIn("NP-NOTCONV", conv_decoy_sps)
        self.assertNotIn("NP-NOTCONC1", conv_decoy_sps)
        self.assertNotIn("NP-NOTCONC2", conv_decoy_sps)
        row_conv.delete()

        # 3. Spotlight MCQ on "concave" NEVER offers unrelated negation "not convex" as an ambiguous option
        MorphPartConsensus.objects.create(
            beetle_id=str(beetles["NP-CONC"].id),
            subject="species:NP-CONC",
            body_part="frons",
            body_region="head",
            x=0.5,
            y=0.4,
            settled=True,
            curator_verified=True,
        )
        for _ in range(10):
            with mock.patch("beetlesgallery.beetles_app.morph_game.random.random", return_value=0.95):
                row_mcq = morph_game.next_question(self.player, submode="locate", region="head", group="species:NP-CONC")
            self.assertIsNotNone(row_mcq)
            self.assertEqual(row_mcq.shown["mode"], "mcq")
            opts_low = [o.lower() for o in row_mcq.shown["options"]]
            self.assertIn("concave", opts_low)
            self.assertNotIn("not convex", opts_low)
            row_mcq.delete()
