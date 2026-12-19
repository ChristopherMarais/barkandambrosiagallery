"""Tests for Unlocks page performance (bounded queries, no correlated subqueries) and the Your labels info modal."""
from datetime import datetime, timedelta
from datetime import timezone as dt_timezone
from unittest import mock

from django.core.cache import cache
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from beetlesgallery.beetles_app import fact_game, game_levels, game_rewards, game_trust
from beetlesgallery.beetles_app.fact_game_models import FactGameAnswer, FactGameReader, PlayerFactSkill
from beetlesgallery.beetles_app.knowledge_models import KnowledgeEvidence, KnowledgeFact, KnowledgeSource
from beetlesgallery.beetles_app.models import (
    AnswerPoints,
    GameAnswer,
    GamePreference,
    GameRound,
    ModelPrediction,
    PlayerScore,
    PlayerSkill,
)
from beetlesgallery.beetles_app.morph_game_models import MorphGameAnswer
from beetlesgallery.beetles_app.orient_game_models import OrientGameAnswer
from beetlesgallery.beetles_app.test_game import AFFINIS
from beetlesgallery.beetles_app.test_game_scoring import ScoringCase


class UnlocksInfoModalTests(ScoringCase):
    def test_your_labels_moved_into_borderless_info_dialog(self):
        self.client.force_login(self.user)
        html = self.client.get(reverse("game_unlocks")).content.decode("utf-8")

        self.assertIn('data-testid="unlocks-info-btn"', html)
        self.assertIn('data-info-dialog-open="unlocks-info-dialog"', html)
        self.assertIn('class="btn-info-icon hit-area"', html)

        dlg_start = html.index('<dialog id="unlocks-info-dialog"')
        dlg_end = html.index("</dialog>", dlg_start) + len("</dialog>")
        dialog_html = html[dlg_start:dlg_end]
        outside_html = html[:dlg_start] + html[dlg_end:]

        for expected in (
            'data-testid="labels-status"',
            "Your labels",
            "Only Naming experts skip review.",
            'data-testid="expert-rule"',
            "How Naming experts are proven",
            "expertise tree",
            "Privacy notice",
        ):
            self.assertIn(expected, dialog_html)

        self.assertNotIn('data-testid="labels-status"', outside_html)
        self.assertNotIn('data-testid="expert-rule"', outside_html)
        self.assertNotIn("How Naming experts are proven", outside_html)
        self.assertNotIn("Only Naming experts skip review.", outside_html)
        self.assertNotIn("data-auto-open", dialog_html)

    def test_new_labels_query_auto_opens_info_dialog_only_when_proposals_active(self):
        GamePreference.objects.create(player=self.user, granted_perks=[game_levels.PROPOSALS])
        self.client.force_login(self.user)

        opened = self.client.get(reverse("game_unlocks") + "?new=labels").content.decode("utf-8")
        self.assertIn('data-auto-open="1"', opened)
        self.assertIn('class="labels-new"', opened)

        plain = self.client.get(reverse("game_unlocks")).content.decode("utf-8")
        self.assertNotIn('data-auto-open="1"', plain)
        self.assertNotIn('class="labels-new"', plain)


class UnlocksPerformanceTests(ScoringCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        PlayerScore.objects.update_or_create(
            player=self.user,
            defaults={"score": 2000.0, "rating": 0.85, "accuracy": 0.90, "judged": 50},
        )
        GamePreference.objects.update_or_create(
            player=self.user,
            defaults={"focus_rank": "genus", "focus_value": "Xyleborus"},
        )

    def _seed_active_play(self, extra_rois=0, prefix="a"):
        full_night = datetime(2024, 1, 25, 22, 30, tzinfo=dt_timezone.utc)
        others = [self.player(f"other_{prefix}_{i}") for i in range(3)]
        wrong = dict(AFFINIS, species="ferrugineus")
        for _ in range(6 + extra_rois):
            roi = self.roi(self.t_affinis)
            ModelPrediction.objects.create(
                roi=roi,
                valid_species_id=self.t_ferr.valid_species_id,
                taxon=self.t_ferr,
                confidence=0.95,
                model_name="m",
                model_version="1",
            )
            for other in others[:2]:
                self.answer(other, roi, wrong, when=full_night)
            self.answer(self.user, roi, AFFINIS, when=full_night)

        rnd_sel = GameRound.objects.create(player=self.user, mode="select", items=[])
        roi_sel = self.roi(self.t_affinis)
        ans_sel = GameAnswer.objects.create(
            round=rnd_sel,
            player=self.user,
            mode="select",
            index=0,
            roi=roi_sel,
            is_check=True,
            tiles=[str(roi_sel.id)] * 25,
            picks=[0],
        )
        AnswerPoints.objects.update_or_create(answer=ans_sel, defaults={"points": 5.0, "detail": {"perfect": True}})

        OrientGameAnswer.objects.create(
            player=self.user,
            beetle=roi_sel,
            kind=OrientGameAnswer.Kind.CHECK,
            choice="dorsal",
            expected="dorsal",
            correct=True,
            points=5.0,
            answered_at=full_night,
        )
        MorphGameAnswer.objects.create(
            player=self.user,
            question=f"mq1_{prefix}",
            beetle_id=str(roi_sel.id),
            subject=f"species:{self.t_affinis.valid_species_id}",
            kind=MorphGameAnswer.Kind.SETTLED,
            choice=MorphGameAnswer.Choice.MATCH,
            right=True,
            points=5.0,
            answered_at=full_night,
        )
        FactGameAnswer.objects.create(
            player=self.user,
            question=f"q1_{prefix}",
            subject=f"species:{self.t_affinis.valid_species_id}",
            section="hosts",
            predicate="has_host",
            kind="real",
            choice=FactGameAnswer.Choice.YES,
            source_shown=True,
            proof=True,
            points=5.0,
            answered_at=full_night,
            shown={"name": "Xyleborus affinis", "statement": {"text": "Pinus"}, "citation": "Ref", "where": "", "link": "https://example.org/1"},
        )
        FactGameAnswer.objects.create(
            player=self.user,
            question=f"q2_{prefix}",
            subject=f"species:{self.t_affinis.valid_species_id}",
            section="hosts",
            predicate="has_host",
            kind="real",
            choice=FactGameAnswer.Choice.YES,
            source_shown=False,
            right=True,
            points=5.0,
            answered_at=full_night + timedelta(minutes=2),
            shown={"name": "Xyleborus affinis", "statement": {"text": "Pinus"}, "citation": "", "where": "", "link": ""},
        )

    def test_unlocks_queries_are_bounded_and_avoid_duplicate_for_player_or_correlated_subqueries(self):
        self._seed_active_play(extra_rois=0)
        self.client.force_login(self.user)

        # Warm availability caches so we measure steady-state page render cost
        self.client.get(reverse("game_unlocks"))

        with CaptureQueriesContext(connection) as first_ctx, mock.patch.object(
            game_levels, "for_player", wraps=game_levels.for_player
        ) as fp_mock, mock.patch.object(
            game_trust, "distinction_experts", wraps=game_trust.distinction_experts
        ) as de_mock:
            res = self.client.get(reverse("game_unlocks"))

        self.assertEqual(res.status_code, 200)
        self.assertEqual(fp_mock.call_count, 1)
        self.assertEqual(de_mock.call_count, 1)
        self.assertLessEqual(
            len(first_ctx),
            26,
            f"Expected <= 26 queries on /game/unlocks/, got {len(first_ctx)}",
        )
        for q in first_ctx.captured_queries:
            sql_upper = q["sql"].upper()
            # Ensure lonewolf/machine never regress to correlated EXISTS / nested subquery per row
            self.assertNotIn("EXISTS (SELECT", sql_upper)

        # Adding more answered ROIs must keep query count constant (O(1))
        self._seed_active_play(extra_rois=6, prefix="b")
        with CaptureQueriesContext(connection) as second_ctx:
            res2 = self.client.get(reverse("game_unlocks"))
        self.assertEqual(res2.status_code, 200)
        self.assertEqual(len(second_ctx), len(first_ctx))

    def test_complete_expert_badge_reuses_precomputed_expertise_without_extra_distinction_call(self):
        PlayerSkill.objects.create(
            player=self.user, rank="species", branch="Xyleborus", correct=20, judged=20, proven=True
        )
        PlayerFactSkill.objects.create(
            player=self.user, rank="genus", branch="Xyleborus", checked=20, checks=15, checks_right=15, proven=True
        )
        FactGameReader.objects.create(player=self.user, answers=20, checks=15, checks_right=15, proven=True)
        FactGameAnswer.objects.create(
            player=self.user,
            question="q_ce",
            subject=f"species:{self.t_affinis.valid_species_id}",
            section="hosts",
            predicate="has_host",
            kind="real",
            choice=FactGameAnswer.Choice.YES,
            source_shown=True,
            proof=True,
            points=5.0,
            answered_at=timezone.now(),
            shown={"name": "Xyleborus affinis", "statement": {"text": "Pinus"}, "citation": "Ref", "where": "", "link": "https://example.org/1"},
        )

        with mock.patch.object(
            game_trust, "distinction_experts", return_value=[("species", "Xyleborus")]
        ) as de_mock:
            have = game_rewards.earned_badges(self.user)

        self.assertEqual(de_mock.call_count, 1)
        self.assertTrue({"expert", "splitter", "lumpsplit", "fact_lit_expert", "complete_expert", "source_proven"} <= have)

    def test_fact_game_available_uses_fast_exists_without_building_full_index(self):
        cache.clear()
        self.assertFalse(fact_game.available())

        src = KnowledgeSource.objects.create(
            source_id="src_avail_test",
            citation="Test Paper",
            kind="paper",
            url="https://example.org/paper",
        )
        fact = KnowledgeFact.objects.create(
            fact_id="fact_avail_test",
            subject=f"species:{self.t_affinis.valid_species_id}",
            section="hosts",
            predicate="has_host",
            label="Pinus strobus",
            in_release=True,
        )
        KnowledgeEvidence.objects.create(
            fact=fact,
            source=src,
            supports=True,
            url="https://example.org/paper",
        )

        with mock.patch.object(fact_game, "_Index", side_effect=AssertionError("available() should not build _Index")):
            self.assertTrue(fact_game.available())
            # Second call hits cache with zero KnowledgeEvidence queries
            with CaptureQueriesContext(connection) as ctx:
                self.assertTrue(fact_game.available())
            self.assertFalse(any("knowledgeevidence" in q["sql"].lower() for q in ctx.captured_queries))

