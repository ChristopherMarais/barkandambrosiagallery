"""
Tests for the unified game progression, unlock order, Fact Check exposure,
dynamic check-rate reduction for proven experts, and specimen/trait difficulty
ecosystem across Classic, Orientation, Morphology Map, Morphology Picker, and Fact Check.
"""
import re
from html.parser import HTMLParser
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from beetlesgallery.beetles_app import (
    fact_game,
    game,
    game_difficulty,
    game_levels,
    game_views,
    morph_game,
    morph_game_rules,
    orient_game,
)
from beetlesgallery.beetles_app.models import (
    Beetles,
    FactGameAnswer,
    FactGameReader,
    GameAnswer,
    GamePreference,
    GameRound,
    ImageAsset,
    KnowledgeFact,
    MorphGameAnswer,
    MorphGamePlayer,
    MorphPartConsensus,
    OrientGameAnswer,
    OrientGamePlayer,
    PlayerScore,
    PlayerSkill,
    RoiDifficulty,
    Taxon,
)
from beetlesgallery.beetles_app.test_fact_game import ReadingCase
from beetlesgallery.beetles_app.test_game import GameCase
from beetlesgallery.beetles_app.testing import make_taxon

User = get_user_model()
TEMPLATES = Path(settings.BASE_DIR) / "beetlesgallery" / "templates" / "beetles"


class DynamicCheckRatioPureTests(SimpleTestCase):
    """Pure unit tests for dynamic_check_ratio across calibrating, calibrated, proven, and low-accuracy states."""

    def test_steps_down_from_calibrating_to_calibrated_to_proven_expert(self):
        self.assertIs(game_levels.dynamic_check_ratio, game_difficulty.dynamic_check_ratio)

        # Beginner / calibrating (< 20 checks, not proven) -> 0.60
        self.assertAlmostEqual(game_difficulty.dynamic_check_ratio(0), 0.60)
        self.assertAlmostEqual(game_difficulty.dynamic_check_ratio(19, accuracy=0.90), 0.60)

        # Calibrated & reliable (>= 20 checks, not proven) -> 0.20 (80% real open work)
        self.assertAlmostEqual(game_difficulty.dynamic_check_ratio(20, accuracy=0.80), 0.20)
        self.assertAlmostEqual(game_difficulty.dynamic_check_ratio(35, accuracy=0.75), 0.20)

        # Proven or expert (strong accuracy) -> 0.10 (90% real open scientific work)
        self.assertAlmostEqual(game_difficulty.dynamic_check_ratio(10, accuracy=0.95, is_proven=True), 0.10)
        self.assertAlmostEqual(game_difficulty.dynamic_check_ratio(50, accuracy=0.92, is_expert=True), 0.10)

        # Low reliability / accuracy always snaps back to 0.60 to recalibrate (even if previously proven)
        self.assertAlmostEqual(game_difficulty.dynamic_check_ratio(30, accuracy=0.50, is_proven=True), 0.60)
        self.assertAlmostEqual(game_difficulty.dynamic_check_ratio(30, accuracy=0.90, is_proven=True, is_reliable=False), 0.60)

    @override_settings(
        GAME_CALIBRATION_CHECKS=12,
        GAME_CHECK_RATIO_NEW=0.55,
        GAME_CHECK_RATIO_KNOWN=0.25,
        GAME_CHECK_RATIO_EXPERT=0.08,
    )
    def test_thresholds_are_tunable_via_settings(self):
        self.assertAlmostEqual(game_difficulty.dynamic_check_ratio(11, accuracy=0.85), 0.55)
        self.assertAlmostEqual(game_difficulty.dynamic_check_ratio(12, accuracy=0.85), 0.25)
        self.assertAlmostEqual(game_difficulty.dynamic_check_ratio(12, accuracy=0.95, is_proven=True), 0.08)

    def test_updated_perks_and_templates_follow_design_theme_no_em_dashes(self):
        for perk_key, (title, text) in game_levels.PERKS.items():
            for chunk in (title, text):
                self.assertNotIn("\u2014", chunk, perk_key)
                self.assertNotIn(" - ", chunk, perk_key)
                self.assertNotIn("\u2013", chunk, perk_key)
        class _ProseExtractor(HTMLParser):
            def __init__(self):
                super().__init__(convert_charrefs=False)
                self._skip = 0
                self.parts = []

            def handle_starttag(self, tag, attrs):
                if tag.lower() in ("style", "script"):
                    self._skip += 1

            def handle_endtag(self, tag):
                if tag.lower() in ("style", "script") and self._skip > 0:
                    self._skip -= 1

            def handle_data(self, data):
                if self._skip == 0:
                    self.parts.append(data)

        for rel in ("game_unlocks.html", "includes/game_split.html", "game_home.html"):
            src = (TEMPLATES / rel).read_text(encoding="utf-8")
            parser = _ProseExtractor()
            parser.feed(src)
            prose = "".join(parser.parts)
            self.assertIsNone(re.search(r"[\u2014]|\s[\u2013]\s|\s-\s", prose), rel)

    def test_developmental_stage_transitions_cover_all_levels(self):
        expected = {
            2: "to hatch",
            3: "to pupate",
            4: "to eclose",
            5: "to bore in",
            6: "to carve a gallery",
            7: "to farm fungus",
            8: "to guard the brood",
            9: "to found a colony",
            10: "until crowned the king",
        }
        self.assertEqual(game_levels.LEVEL_TRANSITIONS, expected)
        for idx in range(len(game_levels.LEVELS) - 1):
            pts, acc, _name, _perks = game_levels.LEVELS[idx]
            checks = game_levels.LEVEL_MIN_CHECKS[idx]
            desc = game_levels.describe(pts, acc if acc > 0 else None, checks=checks)
            self.assertEqual(desc["level"], idx + 1)
            self.assertEqual(desc["next"]["level"], idx + 2)
            self.assertEqual(desc["next"]["transition"], expected[idx + 2])
            self.assertNotIn("\u2014", desc["next"]["transition"])
        top_pts, top_acc, _, _ = game_levels.LEVELS[-1]
        top_checks = game_levels.LEVEL_MIN_CHECKS[-1]
        self.assertIsNone(game_levels.describe(top_pts, top_acc, checks=top_checks)["next"])


class UnlockOrderAndShuffleEcosystemTests(GameCase):
    """Verify easiest -> hardest unlock order, Fact Check immediate exposure, skip tolerance, and split Morph shares."""

    def setUp(self):
        super().setUp()
        cache.clear()
        orient_game.clear_cache()

    def test_unlock_ladder_and_mode_order_easiest_to_hardest(self):
        self.assertEqual(
            game_levels.ALL_GAME_MODE_KEYS,
            ("orient", "pair", "morph_locate", "odd", "source", "select", "morph_pair", "classify"),
        )
        levels_by_key = {k: lvl for k, _name, lvl, _perk, _icon in game_levels.ALL_GAME_MODES}
        self.assertEqual(
            levels_by_key,
            {
                "orient": 1,
                "pair": 1,
                "morph_locate": 1,
                "odd": 2,
                "source": 2,
                "select": 3,
                "morph_pair": 3,
                "classify": 4,
            },
        )
        self.assertEqual(game_levels.morph_locate_level(), 1)
        self.assertEqual(game_levels.fact_check_level(), 2)
        self.assertEqual(game_levels.morph_pair_level(), 3)
        self.assertEqual(game_levels.morph_level(), 3)
        self.assertEqual(game_levels.proposal_level(), 6)

        # Level 1 player already has orient, pair, and morph_locate unlocked (no perk barrier)
        l1_modes = game_levels.unlocked_game_modes(self.user, available_extra={"orient", "morph", "fact"})
        self.assertEqual(l1_modes, ["orient", "pair", "morph_locate"])

        # Level 2 (50 pts, 0 checks) unlocks Odd One Out and Fact Check immediately
        PlayerScore.objects.update_or_create(player=self.user, defaults={"score": 50.0, "rating": 0.0, "accuracy": None, "judged": 0})
        l2_modes = game_levels.unlocked_game_modes(self.user, available_extra={"orient", "morph", "fact"})
        self.assertEqual(l2_modes, ["orient", "pair", "morph_locate", "odd", "source"])

        # Level 3 (150 pts, 50% accuracy, 10+ checks) unlocks Find Them All and Morpho Pair
        PlayerScore.objects.update_or_create(player=self.user, defaults={"score": 150.0, "rating": 0.35, "accuracy": 0.50, "judged": 10})
        l3_modes = game_levels.unlocked_game_modes(self.user, available_extra={"orient", "morph", "fact"})
        self.assertEqual(l3_modes, ["orient", "pair", "morph_locate", "odd", "source", "select", "morph_pair"])

        # Level 4 (400 pts, 60% accuracy, 20+ checks) unlocks Naming
        PlayerScore.objects.update_or_create(player=self.user, defaults={"score": 400.0, "rating": 0.50, "accuracy": 0.60, "judged": 20})
        l4_modes = game_levels.unlocked_game_modes(self.user, available_extra={"orient", "morph", "fact"})
        self.assertEqual(list(l4_modes), list(game_levels.ALL_GAME_MODE_KEYS))

    def test_fact_check_appears_at_session_zero_with_healthy_share_and_survives_single_skip(self):
        self.assertEqual(game_levels.FACT_MIN_SESSION_ANSWERS, 0)
        extra = {"orient", "morph", "fact"}

        # Level 2 (Larva, 50 pts, 0% reliability): Fact Check immediately appears at session_answered=0
        PlayerScore.objects.update_or_create(player=self.user, defaults={"score": 50.0, "rating": 0.0})
        s2 = game_levels.all_mode_shares(self.user, available_extra=extra, session_answered=0)
        self.assertAlmostEqual(sum(s2.values()), 1.0, places=5)
        self.assertIn("fact", s2)
        self.assertGreaterEqual(s2["fact"], 0.15)
        self.assertLessEqual(s2["fact"], 0.24)

        # Single paywalled skip halves weight instead of zeroing Fact Check for the sitting
        s2_skip1 = game_levels.all_mode_shares(self.user, available_extra=extra, session_answered=0, skipped_fact=True)
        self.assertIn("fact", s2_skip1)
        self.assertGreater(s2_skip1["fact"], 0.0)
        self.assertLess(s2_skip1["fact"], s2["fact"])

        # Two consecutive skips keep Fact Check alive at reduced weight; 3+ consecutive skips cool it down
        s2_skip2 = game_levels.all_mode_shares(self.user, available_extra=extra, session_answered=0, fact_skips=2)
        self.assertIn("fact", s2_skip2)
        self.assertLess(s2_skip2["fact"], s2_skip1["fact"])

        s2_skip3 = game_levels.all_mode_shares(self.user, available_extra=extra, session_answered=0, fact_skips=3)
        self.assertNotIn("fact", s2_skip3)

        # Explicit Fact-Check-only selection never goes empty even after 3+ skips
        s2_only = game_levels.all_mode_shares(
            self.user, available_extra=extra, selected_modes=["source"], fact_skips=5,
        )
        self.assertEqual(set(s2_only), {"fact"})
        self.assertAlmostEqual(s2_only["fact"], 1.0, places=5)

    def test_split_morph_locate_tapers_down_while_morph_pair_scales_up(self):
        extra = {"orient", "morph", "fact"}

        s1 = game_levels.all_mode_shares(self.user, available_extra=extra)
        PlayerScore.objects.update_or_create(player=self.user, defaults={"score": 60.0, "rating": 0.0, "accuracy": None, "judged": 0})
        s2 = game_levels.all_mode_shares(self.user, available_extra=extra)
        PlayerScore.objects.update_or_create(player=self.user, defaults={"score": 200.0, "rating": 0.4, "accuracy": 0.55, "judged": 15})
        s3 = game_levels.all_mode_shares(self.user, available_extra=extra)
        PlayerScore.objects.update_or_create(player=self.user, defaults={"score": 500.0, "rating": 0.55, "accuracy": 0.65, "judged": 25})
        s4 = game_levels.all_mode_shares(self.user, available_extra=extra)
        PlayerScore.objects.update_or_create(player=self.user, defaults={"score": 3500.0, "rating": 0.80, "accuracy": 0.82, "judged": 70})
        s7 = game_levels.all_mode_shares(self.user, available_extra=extra)

        # morph_locate tapers down from ~0.20 (L1) -> ~0.15 (L2) -> ~0.10 (L4) -> ~0.06 (L7+)
        self.assertAlmostEqual(s1["morph_locate"], 0.20, delta=0.03)
        self.assertGreater(s1["morph_locate"], s2["morph_locate"])
        self.assertGreater(s2["morph_locate"], s4["morph_locate"])
        self.assertGreater(s4["morph_locate"], s7["morph_locate"])
        self.assertAlmostEqual(s7["morph_locate"], 0.06, delta=0.02)

        # morph_pair unlocks at L3 (~0.14) and grows toward ~0.20 at L7+
        self.assertNotIn("morph_pair", s1)
        self.assertNotIn("morph_pair", s2)
        self.assertAlmostEqual(s3["morph_pair"], 0.14, delta=0.03)
        self.assertGreater(s7["morph_pair"], s3["morph_pair"])
        self.assertAlmostEqual(s7["morph_pair"], 0.20, delta=0.03)

        # _prefs exposes split weights and zero Fact Check cold-start gate
        with mock.patch.object(orient_game, "available", return_value=True), \
                mock.patch.object(morph_game, "available", return_value=True), \
                mock.patch.object(fact_game, "available", return_value=True):
            am = game_views._prefs(self.user)["all_modes"]
        self.assertEqual(am["fact_min_session"], 0)
        self.assertEqual(am["fact_skip_cooldown"], 3)
        self.assertTrue(am["morph_locate_in_mixed"])
        self.assertTrue(am["morph_pair_in_mixed"])
        self.assertGreater(am["morph_pair_weight"], am["morph_locate_weight"])
        self.assertGreater(am["fact_weight"], 0.15)

    def test_game_home_renders_clean_developmental_stage_transitions(self):
        self.client.force_login(self.user)

        def next_line():
            html = self.client.get(reverse("game_home")).content.decode()
            m = re.search(r'data-testid="level-progress-next"[^>]*>(.*?)</div>', html, re.S)
            self.assertIsNotNone(m)
            return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", m.group(1))).strip()

        # Level 1 (Egg, 6 pts) -> "44 pts to hatch", never ": unlocks"
        PlayerScore.objects.update_or_create(player=self.user, defaults={"score": 6.0, "rating": 0.0})
        line_l1 = next_line()
        self.assertEqual(line_l1, "44 pts to hatch")
        self.assertNotIn(": unlocks", line_l1)

        # Level 2 (Larva, 106 pts) -> "44 pts to pupate"
        PlayerScore.objects.update_or_create(player=self.user, defaults={"score": 106.0, "rating": 0.0})
        line_l2 = next_line()
        self.assertEqual(line_l2, "44 pts to pupate")
        self.assertNotIn(": unlocks", line_l2)

        # Level 2 with enough points & checks for Pupa (200 pts, 15 checks) but short on accuracy -> "50% accuracy to pupate"
        PlayerScore.objects.update_or_create(player=self.user, defaults={"score": 200.0, "rating": 0.1, "accuracy": 0.30, "judged": 15})
        self.assertEqual(next_line(), "50% accuracy to pupate")

        # Level 2 with enough points & 100% accuracy but only 2 checks -> "8 more checks to pupate"
        PlayerScore.objects.update_or_create(player=self.user, defaults={"score": 200.0, "rating": 0.5, "accuracy": 1.0, "judged": 2})
        self.assertEqual(next_line(), "8 more checks to pupate")

        # Level 2 with enough points but short on both accuracy and checks -> "50% accuracy and 5 more checks to pupate"
        PlayerScore.objects.update_or_create(player=self.user, defaults={"score": 200.0, "rating": 0.1, "accuracy": 0.2, "judged": 5})
        self.assertEqual(next_line(), "50% accuracy and 5 more checks to pupate")

        # Level 9 (Colony founder, 24880 pts, 92% acc, 160 checks) -> "120 pts until crowned the king"
        PlayerScore.objects.update_or_create(player=self.user, defaults={"score": 24880.0, "rating": 0.90, "accuracy": 0.92, "judged": 160})
        self.assertEqual(next_line(), "120 pts until crowned the king")

        # Level 10 (King of Bark and Ambrosia) -> "Top level"
        PlayerScore.objects.update_or_create(player=self.user, defaults={"score": 30000.0, "rating": 0.95, "accuracy": 0.95, "judged": 150})
        self.assertEqual(next_line(), "Top level")

    def test_game_unlocks_level_bar_renders_developmental_stage_transitions(self):
        self.client.force_login(self.user)

        def unlocks_bar_line():
            html = self.client.get(reverse("game_unlocks")).content.decode()
            m = re.search(r'data-testid="level-progress-detail"[^>]*>(.*?)</p>', html, re.S)
            self.assertIsNotNone(m)
            return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", m.group(1))).strip()

        # Level 1 (Egg, 6 pts) -> "44 pts to hatch"
        PlayerScore.objects.update_or_create(player=self.user, defaults={"score": 6.0, "rating": 0.0, "accuracy": None, "judged": 0})
        self.assertEqual(unlocks_bar_line(), "44 pts to hatch")

        # Level 2 (Larva, 106 pts, 0 checks) -> includes points, accuracy, checks + "to pupate"
        PlayerScore.objects.update_or_create(player=self.user, defaults={"score": 106.0, "rating": 0.0, "accuracy": None, "judged": 0})
        self.assertEqual(unlocks_bar_line(), "44 pts + 50% accuracy + 10 more checks to pupate")

        # Level 2 short only on accuracy -> "50% accuracy to pupate"
        PlayerScore.objects.update_or_create(player=self.user, defaults={"score": 200.0, "rating": 0.1, "accuracy": 0.30, "judged": 15})
        self.assertEqual(unlocks_bar_line(), "50% accuracy to pupate")

        # Level 2 short only on checks -> "8 more checks to pupate"
        PlayerScore.objects.update_or_create(player=self.user, defaults={"score": 200.0, "rating": 0.5, "accuracy": 1.0, "judged": 2})
        self.assertEqual(unlocks_bar_line(), "8 more checks to pupate")

        # Level 3 (Pupa, 200 pts, 60% acc, 20 checks) -> "200 pts to eclose"
        PlayerScore.objects.update_or_create(player=self.user, defaults={"score": 200.0, "rating": 0.5, "accuracy": 0.60, "judged": 20})
        self.assertEqual(unlocks_bar_line(), "200 pts to eclose")

        # Level 9 (Colony founder, 24880 pts, 95% acc, 160 checks) -> "120 pts until crowned the king"
        PlayerScore.objects.update_or_create(player=self.user, defaults={"score": 24880.0, "rating": 0.90, "accuracy": 0.95, "judged": 160})
        self.assertEqual(unlocks_bar_line(), "120 pts until crowned the king")


class ClassicCheckRatioExpertStepDownTests(GameCase):
    """Classic game.check_ratio steps down to GAME_CHECK_RATIO_EXPERT (0.10) for proven experts."""

    def test_classic_check_ratio_steps_down_for_proven_naming_expert_and_veterans(self):
        # Beginner (< 20 checks) -> 0.60
        self.assertAlmostEqual(game.check_ratio(self.user, "classify"), 0.60)

        # Calibrated (20 checks, not proven) -> 0.20
        rnd = GameRound.objects.create(player=self.user, mode="classify", items=[])
        roi = self.roi(self.t_affinis, validated=True)
        for idx in range(20):
            GameAnswer.objects.create(
                round=rnd, player=self.user, mode="classify", index=idx, roi=roi, is_check=True,
            )
        self.assertAlmostEqual(game.check_ratio(self.user, "classify"), 0.20)

        # Proven Naming expert -> 0.10
        PlayerSkill.objects.create(
            player=self.user, rank="genus", branch="Xyleborini", judged=25, correct=24, proven=True,
        )
        self.assertAlmostEqual(game.check_ratio(self.user, "classify"), 0.10)

        # High-rating veteran (>= 50 checks, rating >= 0.75) without PlayerSkill.proven also steps down to 0.10
        vet = User.objects.create_user("classic_veteran", password="pw")
        PlayerScore.objects.create(player=vet, score=2000.0, rating=0.82)
        rnd2 = GameRound.objects.create(player=vet, mode="classify", items=[])
        for idx in range(50):
            GameAnswer.objects.create(
                round=rnd2, player=vet, mode="classify", index=idx, roi=roi, is_check=True,
            )
        self.assertAlmostEqual(game.check_ratio(vet, "classify"), 0.10)


class OrientationEcosystemTests(TestCase):
    """Orientation uses dynamic_check_ratio and scales specimen selection by RoiDifficulty."""

    def setUp(self):
        cache.clear()
        orient_game.clear_cache()
        self.beginner = User.objects.create_user("orient_eco_beg", password="pw")
        self.expert = User.objects.create_user("orient_eco_exp", password="pw")
        PlayerScore.objects.create(player=self.expert, score=3500.0, rating=0.85)
        OrientGamePlayer.objects.create(
            player=self.expert, answers=30, checks=15, checks_right=15, points=80.0, proven=True,
        )
        self.taxon = make_taxon(
            valid_species_id="OR-ECO-1",
            scientific_name="Xyleborus eco",
            subfamily="Scolytinae",
            tribe="Xyleborini",
            genus="Xyleborus",
            species="eco",
        )

    def _roi(self, *, aspect="", validated=False, difficulty=None):
        asset = ImageAsset.objects.create(
            image_file="images/orient_eco.jpg",
            is_validated=True,
            image_width=1000,
            image_height=800,
        )
        roi = Beetles.objects.create(
            image_asset=asset,
            taxon=self.taxon,
            depicts_valid_name_id=self.taxon.valid_species_id,
            aspect=aspect,
            bbox_x=0.1,
            bbox_y=0.1,
            bbox_width=0.5,
            bbox_height=0.5,
            bbox_is_validated=validated,
        )
        if difficulty is not None:
            RoiDifficulty.objects.create(roi=roi, model_difficulty=difficulty)
        return roi

    def test_orient_dynamic_check_ratio_and_roi_difficulty_scaling(self):
        # One check ROI + one open ROI: draw=0.25 is check for beginner (0.60) but open for proven expert (0.10)
        self._roi(aspect="dorsal", validated=True)
        self._roi(aspect="", validated=False)

        with mock.patch("beetlesgallery.beetles_app.orient_game.random.random", return_value=0.25):
            beg_row = orient_game.next_question(self.beginner)
            exp_row = orient_game.next_question(self.expert)
        self.assertEqual(beg_row.kind, OrientGameAnswer.Kind.CHECK)
        self.assertEqual(exp_row.kind, OrientGameAnswer.Kind.OPEN)

        # Specimen RoiDifficulty scaling on open pool: beginner favors easy (0.10), proven expert favors hard (0.90)
        OrientGameAnswer.objects.all().delete()
        Beetles.objects.all().delete()
        easy_rois = {self._roi(aspect="", difficulty=0.10).id for _ in range(4)}
        hard_rois = {self._roi(aspect="", difficulty=0.90).id for _ in range(4)}

        beg_easy = exp_hard = 0
        for _ in range(25):
            r_b = orient_game.next_question(self.beginner)
            if r_b.beetle_id in easy_rois:
                beg_easy += 1
            r_b.delete()
            r_e = orient_game.next_question(self.expert)
            if r_e.beetle_id in hard_rois:
                exp_hard += 1
            r_e.delete()
        self.assertGreater(beg_easy, 15)
        self.assertGreater(exp_hard, 15)


class MorphologyEcosystemTests(TestCase):
    """Morphology Map & Morphology Picker integrate dynamic_check_ratio, landmark granularity, and distractor scaling."""

    def setUp(self):
        cache.clear()
        morph_game.clear_cache()
        self.beginner = User.objects.create_user("morph_eco_beg", password="pw")
        self.expert = User.objects.create_user("morph_eco_exp", password="pw")
        PlayerScore.objects.create(player=self.expert, score=4000.0, rating=0.88)
        MorphGamePlayer.objects.create(
            player=self.expert, answers=40, pins=20, checks=20, checks_right=19, points=400.0, proven=True,
        )

    def _make_species_with_trait(
        self,
        sp_id,
        genus,
        tribe,
        *,
        part="pronotum",
        region="thorax",
        target="pronotum.shape",
        label="smooth",
        aspect="dorsal",
        level="high",
        difficulty=None,
        settled_pin=False,
    ):
        taxon = make_taxon(
            valid_species_id=sp_id,
            scientific_name=f"{genus} {sp_id.lower()}",
            subfamily="Scolytinae",
            tribe=tribe,
            genus=genus,
            species=sp_id.lower(),
        )
        asset = ImageAsset.objects.create(
            image_file=f"images/{sp_id}.jpg",
            is_validated=True,
            image_width=1000,
            image_height=800,
        )
        roi = Beetles.objects.create(
            image_asset=asset,
            taxon=taxon,
            depicts_valid_name_id=sp_id,
            aspect=aspect,
            bbox_x=0.1,
            bbox_y=0.1,
            bbox_width=0.5,
            bbox_height=0.5,
            bbox_is_validated=True,
        )
        if difficulty is not None:
            RoiDifficulty.objects.create(roi=roi, model_difficulty=difficulty)
        fact = KnowledgeFact.objects.create(
            fact_id=f"f:{sp_id}:{target}:{label}",
            subject=f"species:{sp_id}",
            section=KnowledgeFact.Section.TRAITS,
            predicate="has_character_state",
            region=region,
            group=part,
            aspect=f"{part} surface",
            target=target,
            label=label,
            level=level,
            in_release=True,
        )
        if settled_pin:
            MorphPartConsensus.objects.create(
                beetle_id=str(roi.id),
                subject=f"species:{sp_id}",
                body_part=morph_game_rules.canonical_part(part),
                body_region=morph_game_rules.canonical_part(region),
                x=0.5,
                y=0.5,
                settled=True,
                curator_verified=True,
            )
        return taxon, roi, fact

    def test_morph_locate_dynamic_check_ratio_and_landmark_difficulty_scaling(self):
        # 1. Dynamic check ratio: 1 settled pin photo + 1 open photo
        self._make_species_with_trait("ML-CHK", "Xyleborus", "Xyleborini", settled_pin=True)
        self._make_species_with_trait("ML-OPN", "Ips", "Ipini", settled_pin=False)
        morph_game.clear_cache()

        # draw=0.25 -> < 0.60 (beginner wants settled pin check), >= 0.10 (proven expert wants open unsettled photo!)
        with mock.patch("beetlesgallery.beetles_app.morph_game.random.random", return_value=0.25):
            beg_row = morph_game.next_question(self.beginner, submode="locate")
            exp_row = morph_game.next_question(self.expert, submode="locate")
        self.assertIsNotNone(beg_row)
        self.assertIsNotNone(exp_row)
        self.assertTrue(beg_row.pin_check)
        self.assertFalse(exp_row.pin_check)

        # 2. Landmark granularity + RoiDifficulty scaling:
        # Beginners strongly prefer RADIUS_LARGE (pronotum, easy ROI) over RADIUS_FINE (scutellum, hard ROI);
        # proven experts strongly prefer RADIUS_FINE (scutellum, hard ROI).
        MorphGameAnswer.objects.all().delete()
        MorphPartConsensus.objects.all().delete()
        KnowledgeFact.objects.all().delete()
        Beetles.objects.all().delete()
        Taxon.objects.all().delete()
        morph_game.clear_cache()

        for i in range(3):
            self._make_species_with_trait(
                f"ML-EASY-{i}", "Xyleborus", "Xyleborini",
                part="pronotum", region="thorax", target="pronotum.shape", label="rounded", difficulty=0.10,
            )
            self._make_species_with_trait(
                f"ML-FINE-{i}", "Ips", "Ipini",
                part="scutellum", region="scutellum", target="scutellum.shape", label="triangular", difficulty=0.90,
            )
        morph_game.clear_cache()

        beg_large = exp_fine = 0
        for _ in range(25):
            r_b = morph_game.next_question(self.beginner, submode="locate")
            if r_b.body_part == "pronotum":
                beg_large += 1
            r_b.delete()
            r_e = morph_game.next_question(self.expert, submode="locate")
            if r_e.body_part == "scutellum":
                exp_fine += 1
            r_e.delete()
        self.assertGreater(beg_large, 16)
        self.assertGreater(exp_fine, 16)

    def test_morph_picker_profile_and_taxonomic_distractor_hardness_scaling(self):
        # Exposed helper contract for Morphology Picker progression & upcoming multi-select PR
        beg_prof = morph_game.morph_picker_difficulty_profile(self.beginner)
        exp_prof = morph_game.morph_picker_difficulty_profile(self.expert)
        for key in ("level", "proven", "prefer_same_genus", "target_difficulty", "check_ratio"):
            self.assertIn(key, beg_prof)
            self.assertIn(key, exp_prof)
        self.assertFalse(beg_prof["proven"])
        self.assertFalse(beg_prof["prefer_same_genus"])
        self.assertAlmostEqual(beg_prof["check_ratio"], 0.60)
        self.assertTrue(exp_prof["proven"])
        self.assertTrue(exp_prof["prefer_same_genus"])
        self.assertAlmostEqual(exp_prof["check_ratio"], 0.10)
        self.assertGreater(exp_prof["target_difficulty"], beg_prof["target_difficulty"])

        # Seed 1 target species + 3 same-genus distractors + 3 distant-genus distractors
        self._make_species_with_trait(
            "MP-TGT", "Xyleborus", "Xyleborini", target="pronotum.texture", label="smooth", difficulty=0.50,
        )
        for i in range(3):
            self._make_species_with_trait(
                f"MP-CLOSE-{i}", "Xyleborus", "Xyleborini", target="pronotum.texture", label="asperate", difficulty=0.80,
            )
            self._make_species_with_trait(
                f"MP-FAR-{i}", f"Distant{i}", f"Tribe{i}", target="pronotum.texture", label="asperate", difficulty=0.15,
            )
        morph_game.clear_cache()

        beg_row = morph_game.next_question(self.beginner, submode="match", group="species:MP-TGT")
        exp_row = morph_game.next_question(self.expert, submode="match", group="species:MP-TGT")
        self.assertIsNotNone(beg_row)
        self.assertIsNotNone(exp_row)

        beg_decoys = {
            s["species_id"] for idx, s in enumerate(beg_row.shown["slots"])
            if idx != beg_row.shown["target_slot"]
        }
        exp_decoys = {
            s["species_id"] for idx, s in enumerate(exp_row.shown["slots"])
            if idx != exp_row.shown["target_slot"]
        }
        # Beginner gets clearly contrasting distant genera; proven expert gets same-genus look-alikes
        self.assertTrue(all(sid.startswith("MP-FAR-") for sid in beg_decoys), beg_decoys)
        self.assertTrue(all(sid.startswith("MP-CLOSE-") for sid in exp_decoys), exp_decoys)


class FactCheckDynamicRatioTests(ReadingCase):
    """Fact Check steps check share down 0.60 -> 0.20 (calibrated) -> 0.10 (proven expert) and prioritizes harder facts."""

    def test_fact_check_three_tier_check_ratio_and_proven_expert_real_focus(self):
        def kind_at(player, draw):
            FactGameAnswer.objects.filter(player=player, choice="").delete()
            with mock.patch.multiple(
                fact_game,
                TRIES=80,
                random=mock.Mock(wraps=fact_game.random, random=mock.Mock(return_value=draw)),
            ):
                return fact_game.next_question(player).kind

        # 1. Calibrating reader (0 checks): 60% checks
        self.assertEqual(kind_at(self.anna, 0.25), "made")
        self.assertEqual(kind_at(self.anna, 0.45), "sure")
        self.assertEqual(kind_at(self.anna, 0.65), "real")

        # 2. Calibrated reliable non-proven reader (20 checks, 16 right = 80% < 90% proven bar): 20% checks
        for i in range(20):
            self.check(self.ben, right=(i % 5 != 0))
        self.assertFalse(FactGameReader.objects.get(pk=self.ben.pk).proven)
        self.assertEqual(kind_at(self.ben, 0.08), "made")
        self.assertEqual(kind_at(self.ben, 0.15), "sure")
        self.assertEqual(kind_at(self.ben, 0.22), "real")

        # 3. Proven Literature expert (10/10 checks right -> proven=True): 10% checks (90% real open facts!)
        for _ in range(10):
            self.check(self.carla, right=True)
        self.assertTrue(FactGameReader.objects.get(pk=self.carla.pk).proven)
        self.assertEqual(kind_at(self.carla, 0.04), "made")
        self.assertEqual(kind_at(self.carla, 0.07), "sure")
        self.assertEqual(kind_at(self.carla, 0.12), "real")

    def test_level_2_player_can_open_fact_check_web_page_without_reliability(self):
        # Move self.anna to Level 2 (50 pts, 0% reliability) with no granted perks
        GamePreference.objects.filter(player=self.anna).update(granted_perks=[], kept_perks=[])
        PlayerScore.objects.update_or_create(player=self.anna, defaults={"score": 50.0, "rating": 0.0})
        self.client.force_login(self.anna)

        res = self.client.get(reverse("fact_game"))
        self.assertEqual(res.status_code, 200)
        res_next = self.client.post(reverse("fact_game_next"))
        self.assertEqual(res_next.status_code, 200)
