"""
Comprehensive tests for the Orientation game:
- Pure rules (canonical_orientation normalization, scoring, proven-player promotion, consensus)
- Engine, zero-leakage payload, consensus retro-crediting, proven-expert auto-apply, and revert
- Beginner-only All modes gating and full Level 1 -> Level 6 educational progression ladder
- Full-viewport game views, crop ownership isolation, image reporting, curator APIs, Annotate & Game Settings
- Unified rewards, daily goal, PlayerScore, and recompute_game_scores integration
"""
import json
import re
from pathlib import Path
from unittest import mock

from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.test import SimpleTestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from beetlesgallery.beetles_app import (
    fact_game,
    game,
    game_board,
    game_levels,
    game_rewards,
    game_scoring,
    morph_game,
    orient_applied,
    orient_game,
    orient_game_rules as rules,
    orient_game_scores,
)
from beetlesgallery.beetles_app.areas import ANNOTATE, VALIDATE
from beetlesgallery.beetles_app.models import (
    AreaGrant,
    GamePreference,
    GameReport,
    MorphGameAnswer,
    MorphGamePlayer,
    OrientGameAnswer,
    OrientGamePlayer,
    OrientReview,
    PlayerScore,
    PlayerSkill,
)
from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_beetle, make_image, make_taxon

User = get_user_model()


def _make_user(username, *, staff=False, superuser=False):
    return User.objects.create_user(
        username=username,
        email=f"{username}@example.test",
        password="test-password-123",
        is_staff=staff,
        is_superuser=superuser,
    )


def _grant(user, *areas):
    for area in areas:
        AreaGrant.objects.get_or_create(user=user, area=area, defaults={"allowed": True})


class OrientGameRulesTests(SimpleTestCase):
    def test_canonical_orientation_normalizes_all_variants(self):
        cases = [
            ("dorsal", "dorsal"),
            ("Dorsal", "dorsal"),
            ("top", "dorsal"),
            ("Dorsal view", "dorsal"),
            ("dorso-lateral", "dorsal+lateral"),
            ("dorsolateral", "dorsal+lateral"),
            ("Dorso-lateral view", "dorsal+lateral"),
            ("oblique", "oblique"),
            ("3/4", "oblique"),
            ("3/4 view", "oblique"),
            ("ventro-lateral", "lateral+ventral"),
            ("dorsal / lateral", "dorsal+lateral"),
            ("lateral", "lateral"),
            ("side", "lateral"),
            ("side profile", "lateral"),
            ("profile", "lateral"),
            ("ventral", "ventral"),
            ("underside", "ventral"),
            ("bottom", "ventral"),
            ("belly", "ventral"),
            ("frontal", "frontal"),
            ("front", "frontal"),
            ("anterior", "frontal"),
            ("face", "frontal"),
            ("head-on", "frontal"),
            ("posterior", "posterior"),
            ("caudal", "posterior"),
            ("rear", "posterior"),
            ("declivity", "posterior"),
            ("label", "label"),
            ("labels", "label"),
            ("specimen label", "label"),
            ("Pinned paper label", "label"),
            ("", ""),
            (None, ""),
            ("   ", ""),
            ("unknown angle", ""),
            ("habitus", ""),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(rules.canonical_orientation(raw), expected)

    def test_propagatable_orientations_excludes_unclear(self):
        self.assertNotIn("unclear", rules.PROPAGATABLE_ORIENTATIONS)
        for key in ("dorsal", "lateral", "ventral", "frontal", "posterior", "oblique", "label"):
            self.assertIn(key, rules.PROPAGATABLE_ORIENTATIONS)
            self.assertTrue(rules.is_propagatable(key))
        self.assertFalse(rules.is_propagatable("unclear"))
        self.assertFalse(rules.is_propagatable("skip"))

    def test_score_answer_for_checks_settled_open_unclear_and_skip(self):
        self.assertEqual(rules.score_answer("check", "dorsal", "dorsal"), (True, 2.0))
        self.assertEqual(rules.score_answer("check", "dorsal", "lateral"), (False, -4.5))
        self.assertEqual(rules.score_answer("check", "dorsal", "unclear"), (None, 0.0))
        self.assertEqual(rules.score_answer("check", "dorsal", "skip"), (None, 0.0))
        self.assertEqual(rules.score_answer("settled", "ventral", "ventral"), (True, 2.0))
        self.assertEqual(rules.score_answer("settled", "ventral", "dorsal"), (False, 0.0))
        self.assertEqual(rules.score_answer("open", "", "lateral"), (None, 1.0))
        self.assertEqual(rules.score_answer("open", "", "lateral", settled_aspect="lateral"), (True, 2.5))
        self.assertEqual(rules.score_answer("open", "", "dorsal", settled_aspect="lateral"), (False, 1.0))

    def test_orientation_labels_and_hints(self):
        self.assertEqual(rules.ORIENTATION_LABELS["label"], "Not a beetle")
        self.assertEqual(rules.ORIENTATION_HINTS["label"], "")
        self.assertEqual(rules.ORIENTATION_HINTS["unclear"], "")
        self.assertEqual(rules.ORIENTATION_LABELS["tilted"], "Tilted")
        tilted_hint = rules.ORIENTATION_HINTS["tilted"].lower()
        self.assertIn("2 or 3", tilted_hint)
        self.assertIn("angled", tilted_hint)
        self.assertEqual(rules.orientation_label("oblique"), "Tilted (unspecified)")
        self.assertEqual(rules.orientation_label("dorsal+lateral"), "Tilted: Dorsal + Lateral")

    def test_proven_threshold(self):
        self.assertFalse(rules.is_proven(7, 7))
        self.assertTrue(rules.is_proven(8, 8))
        self.assertTrue(rules.is_proven(8, 7))     # 87.5% >= 85%
        self.assertFalse(rules.is_proven(8, 6))    # 75.0% < 85%

    def test_evaluate_consensus_and_auto_apply(self):
        votes = [(1, "dorsal", True, False), (2, "dorsal", True, False), (3, "dorsal", True, False)]
        v = rules.evaluate_consensus(votes)
        self.assertIsNotNone(v)
        self.assertEqual(v.aspect, "dorsal")
        self.assertTrue(v.settled)
        self.assertFalse(v.auto_apply)

        # 3 reliable agree + 1 dissent = 75% -> still settled
        v_75 = rules.evaluate_consensus(votes + [(4, "lateral", True, False)])
        self.assertTrue(v_75.settled)
        self.assertAlmostEqual(v_75.support, 0.75)

        # 2 reliable agree + 1 dissent = 66.7% -> not settled
        v_low = rules.evaluate_consensus(
            [(1, "dorsal", True, False), (2, "dorsal", True, False), (3, "lateral", True, False)]
        )
        self.assertFalse(v_low.settled)

        # 2 proven experts at 100% -> settled AND auto_apply
        v_exp = rules.evaluate_consensus([(1, "lateral", True, True), (2, "lateral", True, True)])
        self.assertTrue(v_exp.settled)
        self.assertTrue(v_exp.proven)
        self.assertTrue(v_exp.auto_apply)

        # Dissenting proven expert blocks auto_apply
        v_split = rules.evaluate_consensus(
            [(1, "lateral", True, True), (2, "lateral", True, True), (3, "dorsal", True, True)]
        )
        self.assertFalse(v_split.auto_apply)


class OrientGameBaseCase(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        orient_game.clear_cache()
        morph_game.clear_cache()
        self.player = _make_user("orient_player")
        self.taxon = make_taxon(
            valid_species_id="999001",
            scientific_name="Syntheticus orientalis",
            subfamily="Scolytinae",
            tribe="Synthetini",
            genus="Syntheticus",
            species="orientalis",
        )
        self._img_counter = 0

    def make_roi(self, *, aspect="", validated=False, taxon=None, deleted=False, image=None):
        self._img_counter += 1
        if image is None:
            image = make_image(
                image_file=f"tests/synth_orient_{self._img_counter}.jpg",
                image_width=800,
                image_height=600,
                is_validated=validated,
            )
        return make_beetle(
            image=image,
            taxon=taxon,
            bbox="validated" if validated else "unvalidated",
            aspect=aspect,
            is_deleted=deleted,
        )

    def make_proven_player(self, username):
        user = _make_user(username)
        for _ in range(rules.PROVEN_MIN_CHECKS):
            gold = self.make_roi(aspect="dorsal", validated=True)
            row = OrientGameAnswer.objects.create(
                player=user,
                beetle=gold,
                kind=OrientGameAnswer.Kind.CHECK,
                expected="dorsal",
            )
            orient_game.answer(user, row.pk, "dorsal")
        og = OrientGamePlayer.objects.get(pk=user.pk)
        self.assertTrue(og.proven)
        return user


class OrientGameEngineAndConsensusTests(OrientGameBaseCase):
    def test_available_without_kg_or_species_validation_and_excludes_labels(self):
        self.assertFalse(orient_game.available())
        # Known specimen-label / non-beetle ROIs are excluded from Aspect play (players use Flag)
        label_roi = self.make_roi(aspect="label", validated=False, taxon=None)
        not_beetle_roi = self.make_roi(aspect="not_a_beetle", validated=False, taxon=None)
        orient_game.clear_cache()
        self.assertFalse(orient_game.available())
        live_ids_before = set(orient_game.playable_orient_rois().values_list("id", flat=True))
        self.assertNotIn(label_roi.id, live_ids_before)
        self.assertNotIn(not_beetle_roi.id, live_ids_before)

        # An unvalidated ROI with no taxon and blank aspect makes Aspect playable
        open_roi = self.make_roi(aspect="", validated=False, taxon=None)
        orient_game.clear_cache()
        self.assertTrue(orient_game.available())
        self.assertIn(open_roi.id, set(orient_game.playable_orient_rois().values_list("id", flat=True)))

        # Deleted or reported ROIs are excluded
        deleted_roi = self.make_roi(aspect="", deleted=True)
        reported_roi = self.make_roi(aspect="")
        GameReport.objects.create(roi=reported_roi, reporter=self.player, reason=GameReport.Reason.BAD_IMAGE)
        live_ids = set(orient_game.playable_orient_rois().values_list("id", flat=True))
        self.assertNotIn(deleted_roi.id, live_ids)
        self.assertNotIn(reported_roi.id, live_ids)

    def test_zero_leakage_question_payload_and_pending_reuse(self):
        roi = self.make_roi(aspect="dorsal", validated=True, taxon=self.taxon)
        row = orient_game.next_question(self.player)
        self.assertIsNotNone(row)
        self.assertEqual(row.beetle_id, roi.id)

        # Calling next_question again before answering reuses the same pending row
        again = orient_game.next_question(self.player)
        self.assertEqual(again.pk, row.pk)

        payload = orient_game.question(row)
        self.assertEqual(set(payload.keys()), {"id", "crop_small", "crop_large", "aspect_ratio", "taxonomy", "choices"})
        serialized = json.dumps(payload)
        self.assertNotIn(str(roi.id), serialized)
        self.assertNotIn("expected", payload)
        self.assertNotIn("kind", payload)
        self.assertNotIn("extra_photos", payload)
        self.assertIsNotNone(payload["taxonomy"])
        self.assertEqual(payload["taxonomy"]["species"], "Syntheticus orientalis")
        self.assertEqual(len(payload["choices"]), 6)
        self.assertNotIn("label", [c["key"] for c in payload["choices"]])
        self.assertNotIn("not_a_beetle", [c["key"] for c in payload["choices"]])

    def test_gold_check_scoring_unclear_and_skip(self):
        gold_right = self.make_roi(aspect="lateral", validated=True)
        gold_wrong = self.make_roi(aspect="ventral", validated=True)
        gold_unclear = self.make_roi(aspect="frontal", validated=True)
        gold_skip = self.make_roi(aspect="posterior", validated=True)

        r1 = OrientGameAnswer.objects.create(player=self.player, beetle=gold_right, kind="check", expected="lateral")
        row1, fresh1 = orient_game.answer(self.player, r1.pk, "lateral", seconds=4)
        self.assertTrue(fresh1)
        self.assertTrue(row1.correct)
        self.assertEqual(row1.points, 2.0)

        r2 = OrientGameAnswer.objects.create(player=self.player, beetle=gold_wrong, kind="check", expected="ventral")
        row2, _ = orient_game.answer(self.player, r2.pk, "dorsal")
        self.assertFalse(row2.correct)
        self.assertEqual(row2.points, -4.5)

        # Unclear is 0 pts and does NOT count against checks/accuracy
        r3 = OrientGameAnswer.objects.create(player=self.player, beetle=gold_unclear, kind="check", expected="frontal")
        row3, _ = orient_game.answer(self.player, r3.pk, "unclear")
        self.assertIsNone(row3.correct)
        self.assertEqual(row3.points, 0.0)

        # Skip is 0 pts and does NOT increment answers/checks
        r4 = OrientGameAnswer.objects.create(player=self.player, beetle=gold_skip, kind="check", expected="posterior")
        row4, _ = orient_game.answer(self.player, r4.pk, "skip")
        self.assertIsNone(row4.correct)
        self.assertEqual(row4.points, 0.0)

        og = OrientGamePlayer.objects.get(pk=self.player.pk)
        self.assertEqual(og.answers, 3)
        self.assertEqual(og.checks, 2)
        self.assertEqual(og.checks_right, 1)
        self.assertAlmostEqual(og.points, 0.0)   # max(0, +2.0 - 4.5 + 0)

    def test_open_vote_consensus_settlement_and_retro_crediting(self):
        target = self.make_roi(aspect="", validated=False)
        players = [_make_user(f"voter_{i}") for i in range(3)]

        # First two voters get +1.0 base points (not yet settled)
        for u in players[:2]:
            row = OrientGameAnswer.objects.create(player=u, beetle=target, kind="open", expected="")
            ans, _ = orient_game.answer(u, row.pk, "oblique")
            self.assertEqual(ans.points, 1.0)
            self.assertIsNone(ans.correct)

        self.assertEqual(orient_game_scores.orient_proposals(roi_ids=[target.id], only_settled=True), {})

        # Third agreeing voter settles consensus and retro-credits +1.5 bonus to all three (+2.5 each)
        row3 = OrientGameAnswer.objects.create(player=players[2], beetle=target, kind="open", expected="")
        orient_game.answer(players[2], row3.pk, "oblique")

        props = orient_game_scores.orient_proposals(roi_ids=[target.id], only_settled=True)
        self.assertIn(target.id, props)
        self.assertEqual(props[target.id]["aspect"], "oblique")
        self.assertEqual(props[target.id]["support"], 1.0)
        self.assertEqual(props[target.id]["answers"], 3)

        for u in players:
            ans = OrientGameAnswer.objects.get(player=u, beetle=target)
            self.assertTrue(ans.correct)
            self.assertEqual(ans.points, 2.5)
            og = OrientGamePlayer.objects.get(pk=u.pk)
            self.assertEqual(og.settled_right, 1)
            self.assertEqual(og.points, 2.5)

        # Rescore is completely idempotent
        orient_game_scores.rescore()
        for u in players:
            self.assertEqual(OrientGamePlayer.objects.get(pk=u.pk).points, 2.5)

    def test_proven_expert_auto_apply_and_curator_revert(self):
        e1 = self.make_proven_player("orient_exp1")
        e2 = self.make_proven_player("orient_exp2")
        curator = _make_user("orient_curator")
        _grant(curator, VALIDATE)

        target = self.make_roi(aspect="raw note before game", validated=False)

        # One proven player is not enough to auto-apply
        r1 = OrientGameAnswer.objects.create(player=e1, beetle=target, kind="open", expected="")
        orient_game.answer(e1, r1.pk, "lateral")
        target.refresh_from_db()
        self.assertEqual(target.aspect, "raw note before game")
        self.assertFalse(OrientReview.objects.filter(roi=target).exists())

        # Second proven player unanimously agreeing triggers automatic application
        r2 = OrientGameAnswer.objects.create(player=e2, beetle=target, kind="open", expected="")
        orient_game.answer(e2, r2.pk, "lateral")
        target.refresh_from_db()
        self.assertEqual(target.aspect, "lateral")
        review = OrientReview.objects.get(roi=target)
        self.assertEqual(review.decision, OrientReview.Decision.ACCEPTED)
        self.assertEqual(review.aspect, "lateral")
        self.assertIsNone(review.reviewed_by)
        latest_hist = target.history.order_by("-history_date", "-history_id").first()
        self.assertEqual(latest_hist.history_change_reason, orient_applied.AUTO_APPLY_REASON)

        # Curator reverts: restores previous aspect, records history reason & DISMISSED review
        restored = orient_applied.revert(target, curator)
        self.assertEqual(restored, "raw note before game")
        target.refresh_from_db()
        self.assertEqual(target.aspect, "raw note before game")
        rev_hist = target.history.order_by("-history_date", "-history_id").first()
        self.assertEqual(rev_hist.history_change_reason, orient_applied.REVERT_REASON)
        newest_rev = OrientReview.objects.filter(roi=target).first()
        self.assertEqual(newest_rev.decision, OrientReview.Decision.DISMISSED)
        self.assertEqual(newest_rev.reviewed_by, curator)

        # Auto-apply never writes onto a previously reviewed/dismissed ROI again
        self.assertEqual(orient_game_scores.auto_apply_expert_orientations([target.id]), [])
        target.refresh_from_db()
        self.assertEqual(target.aspect, "raw note before game")

        # Reverting when nothing is applied raises RevertError("nothing")
        with self.assertRaises(orient_applied.RevertError) as ctx:
            orient_applied.revert(target, curator)
        self.assertEqual(ctx.exception.code, "nothing")

    def test_auto_apply_respects_setting_dissent_and_revert_blocks_changed_aspect(self):
        e1 = self.make_proven_player("orient_exp3")
        e2 = self.make_proven_player("orient_exp4")
        curator = _make_user("orient_curator2")
        _grant(curator, VALIDATE)

        # Disabled setting prevents auto-apply
        t_off = self.make_roi(aspect="", validated=False)
        with override_settings(GAME_AUTO_APPLY_EXPERT_LABELS=False):
            for e in (e1, e2):
                r = OrientGameAnswer.objects.create(player=e, beetle=t_off, kind="open", expected="")
                orient_game.answer(e, r.pk, "ventral")
        t_off.refresh_from_db()
        self.assertEqual(t_off.aspect, "")

        # Dissent between proven players prevents auto-apply
        t_split = self.make_roi(aspect="", validated=False)
        r_a = OrientGameAnswer.objects.create(player=e1, beetle=t_split, kind="open", expected="")
        r_b = OrientGameAnswer.objects.create(player=e2, beetle=t_split, kind="open", expected="")
        orient_game.answer(e1, r_a.pk, "dorsal")
        orient_game.answer(e2, r_b.pk, "lateral")
        t_split.refresh_from_db()
        self.assertEqual(t_split.aspect, "")

        # Revert refuses if someone manually edited aspect after game applied it
        t_changed = self.make_roi(aspect="", validated=False)
        for e in (e1, e2):
            r = OrientGameAnswer.objects.create(player=e, beetle=t_changed, kind="open", expected="")
            orient_game.answer(e, r.pk, "frontal")
        t_changed.refresh_from_db()
        self.assertEqual(t_changed.aspect, "frontal")
        t_changed.aspect = "posterior"
        t_changed.save(update_fields=["aspect"])
        with self.assertRaises(orient_applied.RevertError) as ctx:
            orient_applied.revert(t_changed, curator)
        self.assertEqual(ctx.exception.code, "changed")


class OrientProgressionAndBeginnerGatingTests(OrientGameBaseCase):
    def test_beginner_only_in_all_modes(self):
        # Seed a playable ROI so orient_game.available() is True
        self.make_roi(aspect="dorsal", validated=True)
        orient_game.clear_cache()

        # Level 1 newcomer -> included in All modes
        self.assertTrue(orient_game.is_beginner_for_orientation(self.player))
        self.assertTrue(orient_game.include_in_all_modes(self.player))
        self.assertTrue(game.mixed_includes_orientation(self.player))

        # Level 3 player (still beginner < 4) -> still included
        PlayerScore.objects.update_or_create(player=self.player, defaults={"score": 200, "rating": 0.4, "accuracy": 0.55, "judged": 15})
        self.assertTrue(orient_game.include_in_all_modes(self.player))

        # Level 4+ player -> excluded from All modes
        PlayerScore.objects.update_or_create(player=self.player, defaults={"score": 450, "rating": 0.55, "accuracy": 0.65, "judged": 25})
        self.assertFalse(orient_game.include_in_all_modes(self.player))
        self.assertFalse(game.mixed_includes_orientation(self.player))

        # Proven Orientation player (even at Level 1) -> excluded from All modes
        orient_pro = _make_user("orient_pro_l1")
        OrientGamePlayer.objects.create(player=orient_pro, answers=8, checks=8, checks_right=8, points=40, proven=True)
        self.assertFalse(orient_game.include_in_all_modes(orient_pro))

        # Proven species ID expert (PlayerSkill.proven=True, even at Level 1) -> excluded from All modes
        id_pro = _make_user("species_pro_l1")
        PlayerSkill.objects.create(
            player=id_pro, rank="subfamily", branch="Scolytinae", correct=20, judged=20, lower_bound=0.9, proven=True,
        )
        self.assertFalse(orient_game.include_in_all_modes(id_pro))

    def test_full_level_1_to_level_6_educational_progression(self):
        # Level ladder mapping: Orientation(L1) -> Similarity(L1) -> Morpho Locate(L1)
        # -> Odd One Out(L2) -> Fact Check(L2) -> Find Them All(L3) -> Morpho Pair(L3) -> Naming(L4)
        self.assertEqual(game_levels.game_level("pair"), 1)
        self.assertEqual(game_levels.morph_locate_level(), 1)
        self.assertEqual(game_levels.game_level("odd"), 2)
        self.assertEqual(game_levels.fact_check_level(), 2)
        self.assertEqual(game_levels.game_level("select"), 3)
        self.assertEqual(game_levels.morph_pair_level(), 3)
        self.assertEqual(game_levels.morph_level(), 3)
        self.assertEqual(game_levels.game_level("classify"), 4)
        self.assertEqual(game_levels.proposal_level(), 6)

        self.assertIn(game_levels.FACT_CHECK, game_levels.describe(60, None, checks=0)["perks"])
        self.assertNotIn(game_levels.FACT_CHECK, game_levels.describe(0, None, checks=0)["perks"])
        self.assertIn(game_levels.MORPHOLOGY, game_levels.describe(200, 0.50, checks=10)["perks"])
        self.assertNotIn(game_levels.MORPHOLOGY, game_levels.describe(60, None, checks=0)["perks"])

        # Orientation accuracy & checks contribute to level progression while PROPOSALS remains gated on image checks
        PlayerScore.objects.update_or_create(player=self.player, defaults={"score": 1600, "rating": 0.0, "accuracy": None, "judged": 0})
        OrientGamePlayer.objects.update_or_create(
            player=self.player,
            defaults={"answers": 40, "checks": 40, "checks_right": 40, "points": 200, "proven": True},
        )
        info = game_levels.for_player(self.player)
        self.assertGreaterEqual(info["level"], 6)
        self.assertIn(game_levels.FACT_CHECK, info["perks"])
        self.assertFalse(info["proposals"])   # image checks are still 0

    def test_game_home_and_unlocks_order_and_level_locking(self):
        self.make_roi(aspect="dorsal", validated=True, taxon=self.taxon)
        cache.clear()
        orient_game.clear_cache()

        self.client.force_login(self.player)

        with mock.patch.object(morph_game, "available", return_value=True), \
                mock.patch.object(fact_game, "available", return_value=True):
            # Level 1 Game Home: strict easiest -> hardest 8-card order, Orientation & Morpho Locate open, Fact Check L2 & Morpho Pair L3 locked
            home_l1 = self.client.get(reverse("game_home")).content.decode()
            markers = [
                'data-testid="game-card-orientation"',
                'data-testid="game-card-pair"',
                'data-testid="game-card-morph-locate"',
                'data-testid="game-card-odd"',
                'data-testid="game-card-source"',
                'data-testid="game-card-select"',
                'data-testid="game-card-morph-pair"',
                'data-testid="game-card-classify"',
            ]
            positions = [home_l1.index(m) for m in markers]
            self.assertEqual(positions, sorted(positions))
            self.assertIn(f'aria-label="Play {game_levels.MORPH_LOCATE_NAME}"', home_l1)
            self.assertIn("Unlocks at level 2", home_l1)
            self.assertIn("Unlocks at level 3", home_l1)

            # Unlocking Fact Check (L2) and Morphology Picker (L3) perks opens all cards on Game Home
            GamePreference.objects.update_or_create(
                player=self.player, defaults={"granted_perks": ["morphology", "fact_check"]},
            )
            home_unlocked = self.client.get(reverse("game_home")).content.decode()
            self.assertIn(f'aria-label="Play {game_levels.MORPH_LOCATE_NAME}"', home_unlocked)
            self.assertIn(f'aria-label="Play {game_levels.MORPH_PAIR_NAME}"', home_unlocked)
            self.assertIn('aria-label="Play Fact Check"', home_unlocked)

        # Level 1 Unlocks page displays starter Orientation, Similarity & Morpho Locate under Level 1, plus Fact Check L2 & Morpho Pair L3
        unlocks_html = self.client.get(reverse("game_unlocks")).content.decode()
        self.assertIn('data-testid="level-1-starter-orient"', unlocks_html)
        self.assertIn('data-testid="level-1-starter-pair"', unlocks_html)
        self.assertIn('data-testid="level-1-starter-morph-locate"', unlocks_html)
        self.assertIn(game_levels.MORPH_PAIR_NAME, unlocks_html)
        self.assertIn("Fact Check", unlocks_html)


class OrientGameViewsAndCuratorApiTests(OrientGameBaseCase):
    def test_full_viewport_page_answer_next_skip_and_report_image(self):
        roi1 = self.make_roi(aspect="dorsal", validated=True, taxon=self.taxon)
        roi2 = self.make_roi(aspect="", validated=False)
        self.client.force_login(self.player)

        res = self.client.get(reverse("orient_game"))
        self.assertEqual(res.status_code, 200)
        html = res.content.decode()
        # Full-viewport immersive shell: no section tab bar, preloaded question, info modal, clean buttons, dropdown picker
        self.assertNotIn('data-testid="page-tabs"', html)
        self.assertIn('data-og-preloaded="1"', html)
        self.assertIn('id="og-info-dialog"', html)
        self.assertIn('data-testid="og-submit"', html)
        self.assertIn('data-testid="og-back-btn"', html)
        self.assertIn('data-testid="og-skip-btn"', html)
        self.assertIn('data-testid="game-shortcuts-table"', html)
        self.assertNotIn('data-testid="game-shortcuts-btn"', html)
        self.assertNotIn('data-testid="game-shortcuts-dialog"', html)
        choices_start = html.index('data-testid="og-choices"')
        choices_end = html.index("</div>", choices_start)
        self.assertNotIn('<kbd class="kbd"', html[choices_start:choices_end])
        self.assertIn("Keyboard shortcuts", html)
        self.assertNotIn("Not a beetle", html)
        self.assertNotIn('data-testid="og-choice-label"', html)
        self.assertNotIn("Specimen label", html)
        unclear_start = html.index('data-testid="og-choice-unclear"')
        unclear_end = html.index("</button>", unclear_start)
        self.assertNotIn('class="og-choice-hint"', html[unclear_start:unclear_end])
        self.assertIn('data-testid="og-orient-menu"', html)
        self.assertNotIn('data-testid="og-tilted-toggle"', html)
        self.assertNotIn('role="switch"', html)
        self.assertIn("Pick up to 3.", html)
        self.assertNotIn("Pick up to 3 angles", html)
        for cardinal in ("dorsal", "lateral", "ventral", "frontal", "posterior"):
            marker = f'data-testid="og-choice-{cardinal}"'
            pos = html.index(marker)
            btn_html = html[html.rindex("<button", 0, pos):html.index("</button>", pos)]
            self.assertIn('role="checkbox"', btn_html)
            self.assertIn('data-cardinal="1"', btn_html)
            self.assertIn('class="og-choice-check"', btn_html)
        self.assertNotIn('data-testid="og-choice-tilted"', html)
        self.assertNotIn('data-testid="og-choice-oblique"', html)
        self.assertIn('data-testid="game-mode-picker"', html)
        self.assertIn('data-testid="gmp-item-orient"', html)
        bar_start = html.index('data-testid="gmp-list"')
        bar_end = html.index("</ul>", bar_start)
        mode_bar = html[bar_start:bar_end]
        self.assertLess(mode_bar.index("Aspect"), mode_bar.index("Similarity"))
        self.assertLess(mode_bar.index("Similarity"), mode_bar.index("Odd One Out"))
        self.assertLess(mode_bar.index("Odd One Out"), mode_bar.index("Find Them All"))
        self.assertLess(mode_bar.index("Find Them All"), mode_bar.index("Naming"))

        pending = OrientGameAnswer.objects.get(player=self.player, choice="")

        # Invalid choice and removed non-beetle choices -> 400
        for bad_choice in ("upside_down", "label", "not_a_beetle"):
            bad = self.client.post(reverse("orient_game_answer"), {"id": str(pending.pk), "choice": bad_choice})
            self.assertEqual(bad.status_code, 400, f"Expected 400 for {bad_choice}")

        # Valid answer -> 200 result card + chip (OrientGamePlayer updated)
        ans_res = self.client.post(
            reverse("orient_game_answer"),
            {"id": str(pending.pk), "choice": "dorsal", "seconds": "3"},
        )
        self.assertEqual(ans_res.status_code, 200)
        body = ans_res.json()
        self.assertIn("card", body)
        self.assertIn("result", body)
        self.assertEqual(OrientGamePlayer.objects.get(pk=self.player.pk).answers, 1)
        self.assertGreaterEqual(body["chip"]["today"], 1)

        # POST /next/ serves the remaining ROI
        nxt = self.client.post(reverse("orient_game_next"))
        self.assertEqual(nxt.status_code, 200)
        nxt_body = nxt.json()
        self.assertIsNotNone(nxt_body["q"])
        next_row_id = nxt_body["q"]["id"]
        other_roi_id = roi2.id if pending.beetle_id == roi1.id else roi1.id
        self.assertEqual(OrientGameAnswer.objects.get(pk=next_row_id).beetle_id, other_roi_id)

        # Flag photo via /report-image/ creates an open GameReport and advances
        rep = self.client.post(
            reverse("orient_game_report_image"),
            {"id": str(next_row_id), "reason": "bad_image", "note": "Too dark to see orientation"},
        )
        self.assertEqual(rep.status_code, 200)
        rep_body = rep.json()
        self.assertTrue(rep_body["ok"])
        self.assertTrue(rep_body["advanced"])
        self.assertTrue(
            GameReport.objects.filter(
                roi_id=other_roi_id,
                reporter=self.player,
                reason=GameReport.Reason.BAD_IMAGE,
                status=GameReport.Status.OPEN,
            ).exists()
        )

    def test_crop_endpoint_enforces_owner_isolation(self):
        img_dir = Path(self.media_root) / "tests"
        img_dir.mkdir(parents=True, exist_ok=True)
        img_path = img_dir / "crop_test.png"
        Image.new("RGB", (200, 200), color=(120, 90, 60)).save(img_path, format="PNG")

        asset = make_image(
            image_file="tests/crop_test.png",
            image_width=200,
            image_height=200,
        )
        roi = self.make_roi(aspect="dorsal", image=asset)
        row = OrientGameAnswer.objects.create(player=self.player, beetle=roi, kind="check", expected="dorsal")

        # Owner receives 200 image bytes
        self.client.force_login(self.player)
        ok = self.client.get(reverse("orient_game_crop", args=[row.pk, "small"]))
        self.assertEqual(ok.status_code, 200)
        self.assertTrue(ok["Content-Type"].startswith("image/"))
        if getattr(ok, "file_to_stream", None) is not None:
            ok.file_to_stream.close()

        # Another user receives 404 (cannot peek at someone else's row)
        other = _make_user("other_orient_player")
        self.client.force_login(other)
        denied = self.client.get(reverse("orient_game_crop", args=[row.pk, "small"]))
        self.assertEqual(denied.status_code, 404)

    def test_curator_proposal_review_revert_and_permissions(self):
        target = self.make_roi(aspect="", validated=False)
        voters = [_make_user(f"cur_voter_{i}") for i in range(3)]
        for u in voters:
            row = OrientGameAnswer.objects.create(player=u, beetle=target, kind="open", expected="")
            orient_game.answer(u, row.pk, "posterior")

        basic = _make_user("basic_no_curator")
        annotator = _make_user("annotator_only")
        _grant(annotator, ANNOTATE)
        validator = _make_user("validator_curator")
        _grant(validator, VALIDATE)

        # Basic user gets 403 on all curator endpoints
        self.client.force_login(basic)
        self.assertEqual(
            self.client.get(reverse("game_orient_proposals"), {"image_asset": str(target.image_asset_id)}).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(
                reverse("game_review_orient_proposal", args=[target.id]),
                json.dumps({"decision": "accept"}),
                content_type="application/json",
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(reverse("game_revert_orient_applied", args=[target.id])).status_code,
            403,
        )

        # Annotator can inspect proposals (200) but cannot accept/revert (403 without VALIDATE)
        self.client.force_login(annotator)
        prop_res = self.client.get(reverse("game_orient_proposals"), {"image_asset": str(target.image_asset_id)})
        self.assertEqual(prop_res.status_code, 200)
        prop_data = prop_res.json()
        self.assertIn(str(target.id), prop_data["proposals"])
        self.assertEqual(prop_data["proposals"][str(target.id)]["aspect"], "posterior")
        self.assertEqual(
            self.client.post(
                reverse("game_review_orient_proposal", args=[target.id]),
                json.dumps({"decision": "accept"}),
                content_type="application/json",
            ).status_code,
            403,
        )

        # Validator accepts the proposal -> sets Beetles.aspect and appears under applied
        self.client.force_login(validator)
        acc = self.client.post(
            reverse("game_review_orient_proposal", args=[target.id]),
            json.dumps({"decision": "accept"}),
            content_type="application/json",
        )
        self.assertEqual(acc.status_code, 200)
        self.assertEqual(acc.json()["aspect"], "posterior")
        target.refresh_from_db()
        self.assertEqual(target.aspect, "posterior")

        after_acc = self.client.get(
            reverse("game_orient_proposals"), {"image_asset": str(target.image_asset_id)},
        ).json()
        self.assertNotIn(str(target.id), after_acc["proposals"])
        self.assertIn(str(target.id), after_acc["applied"])
        self.assertTrue(after_acc["applied"][str(target.id)]["current"])

        # Validator reverts the applied orientation -> restores "" and removes from applied
        rev = self.client.post(reverse("game_revert_orient_applied", args=[target.id]))
        self.assertEqual(rev.status_code, 200)
        self.assertEqual(rev.json()["aspect"], "")
        target.refresh_from_db()
        self.assertEqual(target.aspect, "")

        # Dismiss flow on a second ROI
        target2 = self.make_roi(aspect="", validated=False)
        for u in voters:
            row = OrientGameAnswer.objects.create(player=u, beetle=target2, kind="open", expected="")
            orient_game.answer(u, row.pk, "frontal")
        dis = self.client.post(
            reverse("game_review_orient_proposal", args=[target2.id]),
            json.dumps({"decision": "dismiss"}),
            content_type="application/json",
        )
        self.assertEqual(dis.status_code, 200)
        self.assertEqual(dis.json()["decision"], OrientReview.Decision.DISMISSED)
        target2.refresh_from_db()
        self.assertEqual(target2.aspect, "")

    def test_game_play_toolbar_settings_rewards_and_recompute_command(self):
        roi = self.make_roi(aspect="dorsal", validated=True)
        row = OrientGameAnswer.objects.create(player=self.player, beetle=roi, kind="check", expected="dorsal")
        orient_game.answer(self.player, row.pk, "dorsal")

        # Rewards, active days, and unified PlayerScore include Orientation answers
        prog = game_rewards.progress(self.player)
        self.assertGreaterEqual(prog["today"], 1)
        self.assertEqual(len(game_rewards.active_days(self.player)), 1)
        self.assertAlmostEqual(game_scoring.score_for(self.player).score, 2.0)

        # Management command recompute_game_scores keeps Orientation score intact
        PlayerScore.objects.filter(player=self.player).update(score=0.0)
        call_command("recompute_game_scores", "--player", self.player.username)
        self.assertAlmostEqual(game_scoring.score_for(self.player).score, 2.0)

        # game_play/mixed/ shows Orientation first in mode picker and data-orient-in-mixed="1" for beginner
        self.client.force_login(self.player)
        play_html = self.client.get(reverse("game_play", args=["mixed"])).content.decode()
        self.assertIn('data-testid="gmp-item-orient"', play_html)
        self.assertIn('data-orient-in-mixed="1"', play_html)
        self.assertLess(play_html.index('data-testid="gmp-item-orient"'), play_html.index('data-testid="gmp-item-pair"'))

        # Game Settings shows Orientation proposals & applied views section for superuser
        admin = _make_user("orient_admin", staff=True, superuser=True)
        self.client.force_login(admin)
        settings_html = self.client.get(reverse("game_settings")).content.decode()
        self.assertIn('id="orientation"', settings_html)
        self.assertIn('data-testid="orient-proposals-table"', settings_html)
        self.assertIn('data-testid="orient-applied-table"', settings_html)


class OrientAuditHardeningAndProgressionTests(OrientGameBaseCase):
    def test_settings_renders_200_with_accepted_and_auto_applied_orient_reviews(self):
        """Regression test for C2: /game/settings/ must not crash when OrientReview rows exist."""
        admin = _make_user("orient_settings_admin", staff=True, superuser=True)
        _grant(admin, VALIDATE)
        roi_auto = self.make_roi(aspect="dorsal", validated=False)
        roi_manual = self.make_roi(aspect="lateral", validated=False)
        OrientReview.objects.create(
            roi=roi_auto, decision=OrientReview.Decision.ACCEPTED,
            aspect="dorsal", answers=2, support=1.0, reviewed_by=None,
        )
        OrientReview.objects.create(
            roi=roi_manual, decision=OrientReview.Decision.ACCEPTED,
            aspect="lateral", answers=3, support=1.0, reviewed_by=admin,
        )
        PlayerScore.objects.update_or_create(player=self.player, defaults={"score": 10.0, "rating": 0.0})
        GamePreference.objects.update_or_create(player=self.player, defaults={"granted_perks": ["focus_genus"]})
        self.client.force_login(admin)
        res = self.client.get(reverse("game_settings"))
        self.assertEqual(res.status_code, 200)
        html = res.content.decode()
        self.assertIn("Automatic (proven players)", html)
        self.assertIn(admin.username, html)
        self.assertIn("Level 5", html)
        self.assertNotIn(">L5<", html)

    def test_unique_player_beetle_constraint_and_scoped_rescore(self):
        """H4 + H3: duplicate (player, beetle) rejected by DB and rescore(players=[u1]) leaves u2 untouched."""
        roi = self.make_roi(aspect="dorsal", validated=True)
        OrientGameAnswer.objects.create(player=self.player, beetle=roi, kind="check", expected="dorsal")
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                OrientGameAnswer.objects.create(player=self.player, beetle=roi, kind="check", expected="dorsal")

        other = _make_user("orient_other_scope")
        roi2 = self.make_roi(aspect="ventral", validated=True)
        r1 = OrientGameAnswer.objects.get(player=self.player, beetle=roi)
        orient_game.answer(self.player, r1.pk, "dorsal")
        r2 = OrientGameAnswer.objects.create(player=other, beetle=roi2, kind="check", expected="ventral")
        orient_game.answer(other, r2.pk, "ventral")
        OrientGamePlayer.objects.filter(pk=other.pk).update(points=999.0)
        orient_game_scores.rescore(players=[self.player.id])
        self.assertAlmostEqual(OrientGamePlayer.objects.get(pk=other.pk).points, 999.0)

    def test_aspect_only_save_preserves_taxonomy_cache_and_dismiss_revokes_bonus(self):
        """H3 + M3: aspect-only save keeps taxonomy cache; dismissed consensus revokes +1.5 bonus and gold status."""
        target = self.make_roi(aspect="", validated=False)
        with mock.patch("beetlesgallery.beetles_app.views.clear_taxonomy_browser_cache") as clear_cache, \
                self.captureOnCommitCallbacks(execute=True):
            target.aspect = "dorsal"
            target.save(update_fields=["aspect", "last_updated_at"])
        clear_cache.assert_not_called()

        # Settle an open ROI with 3 voters (+2.5 each), then dismiss -> bonus revoked back to +1.0
        target2 = self.make_roi(aspect="", validated=False)
        voters = [_make_user(f"dis_voter_{i}") for i in range(3)]
        for u in voters:
            row = OrientGameAnswer.objects.create(player=u, beetle=target2, kind="open", expected="")
            orient_game.answer(u, row.pk, "oblique")
        self.assertAlmostEqual(OrientGameAnswer.objects.get(player=voters[0], beetle=target2).points, 2.5)

        curator = _make_user("dis_curator")
        _grant(curator, VALIDATE)
        self.client.force_login(curator)
        res = self.client.post(
            reverse("game_review_orient_proposal", args=[target2.id]),
            json.dumps({"decision": "dismiss"}),
            content_type="application/json",
        )
        self.assertEqual(res.status_code, 200)
        ans0 = OrientGameAnswer.objects.get(player=voters[0], beetle=target2)
        self.assertIsNone(ans0.correct)
        self.assertAlmostEqual(ans0.points, 1.0)

        # Unclear answers never count toward daily goal or active days (stops Unclear farming)
        unclear_user = _make_user("unclear_farmer")
        roi_u = self.make_roi(aspect="dorsal", validated=True)
        ru = OrientGameAnswer.objects.create(player=unclear_user, beetle=roi_u, kind="check", expected="dorsal")
        orient_game.answer(unclear_user, ru.pk, "unclear")
        self.assertEqual(game_rewards.progress(unclear_user)["today"], 0)
        self.assertEqual(game_rewards.active_days(unclear_user), set())

    def test_tunable_point_settings_override_defaults(self):
        roi = self.make_roi(aspect="dorsal", validated=True)
        with override_settings(GAME_POINTS_ORIENT_CHECK_RIGHT=3.5, GAME_POINTS_ORIENT_CHECK_WRONG=-5.0):
            r = OrientGameAnswer.objects.create(player=self.player, beetle=roi, kind="check", expected="dorsal")
            ans, _ = orient_game.answer(self.player, r.pk, "dorsal")
            self.assertAlmostEqual(ans.points, 3.5)

    def test_server_side_mode_locks_and_no_superuser_bypass(self):
        """Locked Level 1 players redirect from /game/play/classify/ and get 403 on game_start; superuser follows perks."""
        self.client.force_login(self.player)
        res = self.client.get(reverse("game_play", args=["classify"]))
        self.assertRedirects(res, reverse("game_unlocks"), fetch_redirect_response=False)

        start_res = self.client.post(
            reverse("game_start"), json.dumps({"mode": "classify"}), content_type="application/json",
        )
        self.assertEqual(start_res.status_code, 403)
        self.assertIn("level 4", start_res.json()["error"])

        # Superuser without Level 2/3 perks still sees Fact Check (L2) and Morpho Pair (L3) locked
        su = _make_user("su_no_bypass", staff=True, superuser=True)
        self.client.force_login(su)
        self.assertRedirects(
            self.client.get(reverse("game_play", args=["classify"])),
            reverse("game_unlocks"),
            fetch_redirect_response=False,
        )
        with mock.patch.object(morph_game, "available", return_value=True), \
                mock.patch.object(fact_game, "available", return_value=True):
            home = self.client.get(reverse("game_home")).content.decode()
            self.assertIn("Unlocks at level 2", home)
            self.assertIn("Unlocks at level 3", home)

        # Granting identification unlocks /game/play/classify/
        GamePreference.objects.update_or_create(player=self.player, defaults={"granted_perks": ["identification"]})
        self.client.force_login(self.player)
        self.assertEqual(self.client.get(reverse("game_play", args=["classify"])).status_code, 200)

    def test_double_rounding_fix_morph_rating_and_leaderboard_parity(self):
        # Double-rounding fix: 27.4 rounds to 27 -> points_needed must be 23 (27 + 23 = 50, never 51)
        desc = game_levels.describe(27.4, 0.0)
        self.assertEqual(round(desc["score"]) + desc["next"]["points_needed"], 50)

        # MorphGamePlayer accuracy & checks lift level while keeping PROPOSALS gated on image checks
        PlayerScore.objects.update_or_create(player=self.player, defaults={"score": 1600.0, "rating": 0.0, "accuracy": None, "judged": 0})
        MorphGamePlayer.objects.update_or_create(
            player=self.player, defaults={"answers": 40, "checks": 40, "checks_right": 40, "points": 200.0, "proven": True},
        )
        info = game_levels.for_player(self.player)
        self.assertGreaterEqual(info["level"], 6)
        self.assertFalse(info["proposals"])
        self.assertEqual(game_levels.level_checks_for([self.player.id])[self.player.id], (40, 40))

        # Orientation-only player with score > 0 appears on both weekly and all-time leaderboards + weekly_wins
        only_orient = _make_user("orient_board_user")
        roi = self.make_roi(aspect="dorsal", validated=True)
        row = OrientGameAnswer.objects.create(player=only_orient, beetle=roi, kind="check", expected="dorsal")
        orient_game.answer(only_orient, row.pk, "dorsal")
        week_rows = game_board.board(period="week", tab="all")
        all_rows = game_board.board(period="all", tab="all")
        self.assertIn(only_orient.id, [r["player_id"] for r in week_rows])
        self.assertIn(only_orient.id, [r["player_id"] for r in all_rows])

        # Move answer into last week -> shows in weekly_wins() and last_week_top()
        last_week = game.week_start() - timedelta(days=2)
        OrientGameAnswer.objects.filter(pk=row.pk).update(answered_at=last_week)
        game_board.forget_board_cache()
        wins = game_board.weekly_wins(player_id=only_orient.id)
        self.assertTrue(wins)
        top = game_board.last_week_top()
        self.assertIn(only_orient.id, [r["player_id"] for r in top])

    def test_new_badges_capitalized_level_toasts_and_cross_game_recap(self):
        roi = self.make_roi(aspect="dorsal", validated=True)
        before = game_rewards.progress(self.player)
        row = OrientGameAnswer.objects.create(player=self.player, beetle=roi, kind="check", expected="dorsal")
        orient_game.answer(self.player, row.pk, "dorsal")
        row.refresh_from_db()
        after = game_rewards.progress(self.player)
        events = game_rewards.play_events(
            self.player, before, now=after, answered_at=row.answered_at, source="orient",
        )
        self.assertIn("First aspect", [e["title"] for e in events if e["kind"] == "badge"])

        # Playing Morphology too earns morph1 AND cross-game "both" (All-rounder)
        MorphGameAnswer.objects.create(
            player=self.player,
            question="synth-q1",
            beetle_id=str(roi.id),
            subject=f"species:{self.taxon.valid_species_id}",
            format=MorphGameAnswer.Format.CHECK_PHOTO,
            body_part="pronotum",
            character="shape",
            choice=MorphGameAnswer.Choice.MATCH,
            right=True,
            points=3.0,
            answered_at=timezone.now(),
        )
        earned = game_rewards.earned_badges(self.player)
        self.assertTrue({"orient1", "morph1", "both"} <= earned)

        # Cross-game recap aggregates Orientation + Morphology points and labelled count
        rec = game_rewards.recap(self.player, timezone.now() - timedelta(minutes=5))
        self.assertEqual(rec["labelled"], 2)
        self.assertAlmostEqual(rec["points"], 5.0)
        self.assertEqual(rec["scored"], 2)
        self.assertEqual(rec["right"], 2)

        # Level 2 & Level 3 unlock toasts keep Fact Check & Morpho Pair capitalized
        before_l1 = dict(after, level=1, perks=sorted(game_levels.unlocked_perks(0)))
        after_l2 = dict(after, level=2, level_name="Larva", perks=sorted(game_levels.unlocked_perks(1)))
        ev2 = game_rewards.play_events(self.player, before_l1, badges=False, now=after_l2)
        self.assertIn("Fact Check", next(e for e in ev2 if e["kind"] == "level")["text"])
        after_l3 = dict(after, level=3, level_name="Pupa", perks=sorted(game_levels.unlocked_perks(2)))
        ev3 = game_rewards.play_events(self.player, after_l2, badges=False, now=after_l3)
        self.assertIn(game_levels.MORPH_PAIR_NAME, next(e for e in ev3 if e["kind"] == "level")["text"])

    def test_all_mode_shares_dynamic_progression_warmup_and_cooldown(self):
        extra = {"orient", "morph", "fact"}
        # Level 1 beginner: Orientation (~35%) + Morpho Locate (~20%) + Similarity (~45%); no Morpho Pair or Fact Check
        s1 = game_levels.all_mode_shares(self.player, available_extra=extra, session_answered=0)
        self.assertAlmostEqual(sum(s1.values()), 1.0, places=5)
        self.assertAlmostEqual(s1["orient"], 0.35, delta=0.05)
        self.assertAlmostEqual(s1["morph_locate"], 0.20, delta=0.03)
        self.assertNotIn("morph_pair", s1)
        self.assertNotIn("fact", s1)

        # Level 2 tapers Orientation & Morpho Locate, and immediately activates Fact Check at session_answered=0
        PlayerScore.objects.update_or_create(player=self.player, defaults={"score": 60.0, "rating": 0.0})
        s2 = game_levels.all_mode_shares(self.player, available_extra=extra, session_answered=0)
        self.assertGreater(s1["orient"], s2["orient"])
        self.assertGreater(s1["morph_locate"], s2["morph_locate"])
        self.assertIn("fact", s2)
        self.assertGreaterEqual(s2["fact"], 0.14)

        # Level 3 tapers Orientation further and introduces Morpho Pair (easing down on low accuracy)
        PlayerScore.objects.update_or_create(player=self.player, defaults={"score": 200.0, "rating": 0.4, "accuracy": 0.70, "judged": 20})
        s3 = game_levels.all_mode_shares(self.player, available_extra=extra)
        self.assertGreater(s2["orient"], s3["orient"])
        self.assertIn("morph_pair", s3)
        MorphGamePlayer.objects.update_or_create(
            player=self.player, defaults={"answers": 10, "checks": 10, "checks_right": 3, "points": 10.0},
        )
        s3_low = game_levels.all_mode_shares(self.player, available_extra=extra)
        self.assertLess(s3_low["morph_pair"], s3["morph_pair"])

        # Level 4+: Orientation drops out completely (0.0)
        MorphGamePlayer.objects.filter(player=self.player).delete()
        PlayerScore.objects.update_or_create(player=self.player, defaults={"score": 450.0, "rating": 0.55, "accuracy": 0.65, "judged": 25})
        s4 = game_levels.all_mode_shares(self.player, available_extra=extra)
        self.assertNotIn("orient", s4)

        # Fact Check survives a single skip (halved weight) and cools down only after 3 consecutive skips
        s4_skip1 = game_levels.all_mode_shares(self.player, available_extra=extra, session_answered=0, skipped_fact=True)
        self.assertIn("fact", s4_skip1)
        self.assertLess(s4_skip1["fact"], s4["fact"])
        s4_skip3 = game_levels.all_mode_shares(self.player, available_extra=extra, session_answered=10, fact_skips=3)
        self.assertNotIn("fact", s4_skip3)


class OrientBackAndReviewTests(OrientGameBaseCase):
    def test_initial_page_renders_disabled_back_button_review_container_and_shortcut_help(self):
        self.make_roi(aspect="dorsal", validated=True, taxon=self.taxon)
        self.client.force_login(self.player)

        res = self.client.get(reverse("orient_game"))
        self.assertEqual(res.status_code, 200)
        html = res.content.decode()

        # Back button rendered in question footer, disabled initially before any photo is answered
        self.assertIn('data-testid="og-back-btn"', html)
        back_start = html.index('data-testid="og-back-btn"')
        back_tag_start = html.rindex("<button", 0, back_start)
        back_end = html.index("</button>", back_start) + len("</button>")
        back_markup = html[back_tag_start:back_end]
        self.assertIn("disabled", back_markup)
        self.assertIn('aria-disabled="true"', back_markup)
        self.assertIn(">Previous<", back_markup)
        self.assertIn("&#9003;", back_markup)

        # Hidden read-only review host container present beside #og-card
        self.assertIn('id="og-review"', html)
        self.assertIn('data-testid="og-review"', html)

        # Info dialog embeds the standardized shortcuts table cleanly without prose em-dashes, en-dashes, or spaced hyphens
        dlg_start = html.index('id="og-info-dialog"')
        dlg_end = html.index("</dialog>", dlg_start) + len("</dialog>")
        dlg_html = html[dlg_start:dlg_end]
        self.assertIn('data-testid="game-shortcuts-table"', dlg_html)
        self.assertIn("<kbd>Backspace</kbd>", dlg_html)
        self.assertIn("<kbd>Z</kbd>", dlg_html)
        self.assertIn("tap <kbd>Ctrl</kbd>", dlg_html)
        self.assertIn("Previous (review previous round)", dlg_html)
        self.assertIsNone(re.search(r"[\u2014\u2013]| - ", dlg_html))

    def test_answer_and_skip_return_complete_review_payload_without_skip_leakage(self):
        roi_gold = self.make_roi(aspect="dorsal", validated=True, taxon=self.taxon)
        roi_skip = self.make_roi(aspect="ventral", validated=True, taxon=self.taxon)
        self.client.force_login(self.player)

        row1 = OrientGameAnswer.objects.create(
            player=self.player, beetle=roi_gold, kind=OrientGameAnswer.Kind.CHECK, expected="dorsal",
        )
        ans_res = self.client.post(
            reverse("orient_game_answer"),
            {"id": str(row1.pk), "choice": "dorsal", "seconds": "2"},
        )
        self.assertEqual(ans_res.status_code, 200)
        body = ans_res.json()
        self.assertIn('data-testid="og-result-card"', body["card"])
        self.assertIn('data-testid="og-back-btn"', body["card"])
        r = body["result"]
        self.assertEqual(r["id"], row1.pk)
        self.assertEqual(r["verdict"], "right")
        self.assertEqual(r["choice"], "dorsal")
        self.assertEqual(r["choice_label"], "Dorsal")
        self.assertEqual(r["expected_label"], "Dorsal")
        self.assertEqual(r["points"], 2.0)
        self.assertEqual(r["points_text"], "+2 pts")
        self.assertEqual(r["species_name"], "Syntheticus orientalis")
        self.assertTrue(r["crop_small"])
        self.assertTrue(r["crop_large"])
        self.assertTrue(r["headline"])
        self.assertEqual(r["detail"], "")
        self.assertNotIn("og-result-detail", body["card"])

        # Skipping returns a reviewable skipped_card and result with zero expected/species leakage
        row2 = OrientGameAnswer.objects.create(
            player=self.player, beetle=roi_skip, kind=OrientGameAnswer.Kind.CHECK, expected="ventral",
        )
        skip_res = self.client.post(
            reverse("orient_game_answer"),
            {"id": str(row2.pk), "choice": "skip", "seconds": "1"},
        )
        self.assertEqual(skip_res.status_code, 200)
        skip_body = skip_res.json()
        self.assertTrue(skip_body["skipped"])
        self.assertIn("skipped_card", skip_body)
        self.assertIn('data-testid="og-result-card"', skip_body["skipped_card"])
        self.assertIn("Skipped", skip_body["skipped_card"])
        sr = skip_body["result"]
        self.assertEqual(sr["id"], row2.pk)
        self.assertEqual(sr["verdict"], "skip")
        self.assertEqual(sr["choice"], "skip")
        self.assertEqual(sr["choice_label"], "Skipped")
        self.assertEqual(sr["expected"], "")
        self.assertEqual(sr["expected_label"], "")
        self.assertEqual(sr["species_name"], "")
        self.assertEqual(sr["points"], 0.0)
        self.assertEqual(sr["points_text"], "")
        self.assertNotIn("0 pts", skip_body["skipped_card"])
        self.assertNotIn("Ventral", skip_body["skipped_card"])
        self.assertNotIn("Syntheticus", skip_body["skipped_card"])

    def test_first_open_vote_detail_shows_submitted_for_review_by_curators(self):
        roi_open = self.make_roi(aspect="", validated=False, taxon=self.taxon)
        self.client.force_login(self.player)

        row = OrientGameAnswer.objects.create(
            player=self.player, beetle=roi_open, kind=OrientGameAnswer.Kind.OPEN, expected="",
        )
        ans_res = self.client.post(
            reverse("orient_game_answer"),
            {"id": str(row.pk), "choice": "dorsal", "seconds": "2"},
        )
        self.assertEqual(ans_res.status_code, 200)
        body = ans_res.json()
        r = body["result"]
        self.assertEqual(r["verdict"], "open")
        self.assertEqual(r["headline"], "Submitted for review")
        self.assertEqual(r["detail"], "Submitted for review by curators.")
        self.assertIn("Submitted for review by curators.", body["card"])
        self.assertNotIn("First vote on this photo", body["card"])
        self.assertNotIn("once other players agree", body["card"])

    def test_flagging_reviewed_row_preserves_live_pending_question(self):
        roi1 = self.make_roi(aspect="dorsal", validated=True, taxon=self.taxon)
        roi2 = self.make_roi(aspect="lateral", validated=True, taxon=self.taxon)
        self.client.force_login(self.player)

        row1 = OrientGameAnswer.objects.create(
            player=self.player, beetle=roi1, kind=OrientGameAnswer.Kind.CHECK, expected="dorsal",
        )
        orient_game.answer(self.player, row1.pk, "dorsal")
        row1.refresh_from_db()

        # Advance to create the live pending question for roi2
        nxt = self.client.post(reverse("orient_game_next"))
        self.assertEqual(nxt.status_code, 200)
        live_row_id = nxt.json()["q"]["id"]
        live_row = OrientGameAnswer.objects.get(pk=live_row_id)
        self.assertEqual(live_row.beetle_id, roi2.id)
        self.assertEqual(live_row.choice, "")

        # Flagging the previously answered row during review does NOT advance or mutate either row's score
        rep = self.client.post(
            reverse("orient_game_report_image"),
            {"id": str(row1.pk), "reason": "bad_box", "note": "Crop misses beetle"},
        )
        self.assertEqual(rep.status_code, 200)
        rep_body = rep.json()
        self.assertTrue(rep_body["ok"])
        self.assertFalse(rep_body["advanced"])
        self.assertNotIn("card", rep_body)
        self.assertTrue(
            GameReport.objects.filter(
                roi=roi1,
                reporter=self.player,
                reason=GameReport.Reason.BAD_BOX,
                status=GameReport.Status.OPEN,
            ).exists()
        )

        # Original answered row is unchanged and live pending question is still active
        row1.refresh_from_db()
        live_row.refresh_from_db()
        self.assertEqual(row1.choice, "dorsal")
        self.assertEqual(row1.points, 2.0)
        self.assertEqual(live_row.choice, "")
        self.assertEqual(orient_game.next_question(self.player).pk, live_row.pk)

    def test_orient_game_js_and_css_implement_session_review_stack_and_controls(self):
        base = Path(settings.BASE_DIR) / "beetlesgallery"
        og_js = (base / "static" / "js" / "orient_game.js").read_text(encoding="utf-8")
        og_css = (base / "static" / "css" / "orient_game.css").read_text(encoding="utf-8")

        for expected in (
            "MAX_HISTORY",
            "function recordHistory(",
            "function reviewableLength(",
            "function canStepBack(",
            "function syncBackButtons(",
            "function openReview(",
            "function exitReview(",
            'back: ["Backspace", "z"]',
            'st.dataset.ogPhase = "review"',
            "og-review-light-panel",
            "og-review-return",
            '"Back to game"',
            "og-review-body",
            "og-flagged-note",
            "wasReviewing || !(data && data.card)",
            "entry.flagged = true",
        ):
            self.assertIn(expected, og_js)

        for removed in ("og-review-prev", "og-review-next", "og-review-pos", "Return to current", "og-previous-dialog", "openPreviousDialog"):
            self.assertNotIn(removed, og_js)

        for css_rule in (
            "#og-card[hidden]",
            "#og-review[hidden]",
            ".og-empty-back[hidden]",
            ".og-back-btn",
            ".og-flagged-note",
            ".og-previous-page",
            ".og-previous-head",
            ".og-previous-close",
            ".og-previous-body",
        ):
            self.assertIn(css_rule, og_css)
        self.assertNotIn(".og-previous-dialog", og_css)

        # Zero em-dashes, en-dashes, or spaced hyphens in Orientation templates or JS copy
        for rel in (
            "templates/beetles/orient_game.html",
            "templates/beetles/includes/orient_game_question.html",
            "templates/beetles/includes/orient_game_result.html",
        ):
            src = (base / rel).read_text(encoding="utf-8")
            self.assertIsNone(re.search(r"[\u2014\u2013]| - ", src), rel)
