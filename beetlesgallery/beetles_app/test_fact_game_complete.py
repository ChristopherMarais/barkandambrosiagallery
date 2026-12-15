"""
Tests for G2-G6: Check the Source completion (memory recall, unified scoring & leaderboard tabs,
accuracy by kind of fact, progressive unlocks & badges & daily goal/streak, Literature & Complete expertise).
Uses only synthetic made-up facts from ReadingCase (never real knowledge-graph data).
"""
from datetime import timedelta
from unittest import mock

from django.urls import reverse
from django.utils import timezone

from beetlesgallery.beetles_app import (
    fact_game,
    fact_game_rules,
    fact_game_scores,
    game_board,
    game_levels,
    game_rewards,
    game_scoring,
    game_trust,
)
from beetlesgallery.beetles_app.fact_game_models import FactGameAnswer, PlayerFactSkill
from beetlesgallery.beetles_app.models import (
    AnswerPoints,
    GameAnswer,
    GameRound,
    KnowledgeVote,
    PlayerScore,
    PlayerSkill,
)
from beetlesgallery.beetles_app.test_fact_game import ALBA, SCHEDL, WOOD, ReadingCase
from beetlesgallery.beetles_app.testing import make_beetle


class RecallTests(ReadingCase):
    """G2: memory recall without source after RECALL_DELAY_DAYS."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.anna)

    def test_recall_not_due_before_delay_and_due_after_delay(self):
        self.settle()
        row = self.ask(self.anna, "yes", fact_id="h2", source=SCHEDL)
        # Freshly answered: not due yet
        self.assertIsNone(fact_game.next_question(self.anna, mode="recall"))

        # Age past RECALL_DELAY_DAYS (3 days)
        old = timezone.now() - timedelta(days=fact_game.recall_delay_days() + 1)
        FactGameAnswer.objects.filter(pk=row.pk).update(answered_at=old)

        rec = fact_game.next_question(self.anna, mode="recall")
        self.assertIsNotNone(rec)
        self.assertEqual(rec.round, 2)
        self.assertFalse(rec.source_shown)
        self.assertEqual(rec.question, row.question)

        # Card hides source citation/link and omits "can't open source"
        q_ctx = fact_game.question(rec)
        self.assertTrue(q_ctx["is_recall"])
        self.assertEqual((q_ctx["citation"], q_ctx["link"]), ("", ""))

        resp = self.client.post(reverse("fact_game_next"), {"mode": "recall"}).json()
        self.assertIn('data-testid="fg-recall"', resp["card"])
        self.assertNotIn('data-testid="fg-open"', resp["card"])
        self.assertNotIn('data-testid="fg-no-access"', resp["card"])

    def test_recall_scoring_does_not_alter_proof_flags_or_settling(self):
        self.settle()
        orig = self.ask(self.anna, "yes", fact_id="h2", source=SCHEDL)
        old = timezone.now() - timedelta(days=5)
        FactGameAnswer.objects.filter(pk=orig.pk).update(answered_at=old)

        rec = fact_game.next_question(self.anna, mode="recall")
        # Recall refuses "absent" and "no_access"
        for bad in ("absent", "no_access"):
            r = self.client.post(reverse("fact_game_answer"), {"id": rec.pk, "pick": bad})
            self.assertEqual(r.status_code, 400)

        # Correct recall earns recall_points_worth (+30) and never sets proof or creates a flag
        ans = self.client.post(reverse("fact_game_answer"), {"id": rec.pk, "pick": "yes"}).json()
        rec.refresh_from_db()
        self.assertTrue(rec.right)
        self.assertIsNone(rec.proof)
        self.assertEqual(rec.flag, "")
        self.assertEqual(rec.points, fact_game_scores.recall_points_worth())
        self.assertIn("Memory check", ans["card"])
        self.assertIn("You remembered this fact", ans["card"])
        self.assertFalse(KnowledgeVote.objects.exists())

        # Never offered a second recall for the same question
        self.assertIsNone(fact_game.next_question(self.anna, mode="recall"))

    def test_wrong_recall_costs_nothing_and_does_not_flag(self):
        self.settle()
        orig = self.ask(self.anna, "yes", fact_id="h2", source=SCHEDL)
        FactGameAnswer.objects.filter(pk=orig.pk).update(answered_at=timezone.now() - timedelta(days=5))
        rec = fact_game.next_question(self.anna, mode="recall")
        self.say(rec, "no")
        rec.refresh_from_db()
        self.assertFalse(rec.right)
        self.assertEqual(rec.points, 0.0)
        self.assertIsNone(rec.proof)
        self.assertFalse(KnowledgeVote.objects.exists())


class UnifiedScoringAndBoardTests(ReadingCase):
    """G3: unified score + recompute parity + image-only rating/rank_unlock + All/Images/Reading tabs."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.anna)

    def test_unified_score_and_recompute_match_and_image_rating_stays_separate(self):
        self.ask(self.anna, "yes", fact_id="h2", source=SCHEDL)
        self.ask(self.anna, "no", kind="made", says=ALBA)
        score_before = PlayerScore.objects.get(player=self.anna)
        self.assertEqual(score_before.score, 100.0)
        self.assertEqual(score_before.rating, 0.0)
        self.assertEqual(score_before.viewed, 0)
        self.assertEqual(score_before.judged, 0)

        # recompute() produces the exact same unified score
        game_scoring.recompute([self.anna.pk])
        score_after = PlayerScore.objects.get(player=self.anna)
        self.assertEqual(score_after.score, score_before.score)
        self.assertEqual(score_after.rating, 0.0)

        # Image rank_unlock and PROPOSALS never open from Check the Source alone
        ranks = game_levels.rank_for(self.anna)
        self.assertEqual(ranks["rank"], "subfamily")
        info = game_levels.for_player(self.anna)
        self.assertFalse(info["proposals"])

    def test_leaderboard_tabs_all_images_reading(self):
        # Anna plays only Check the Source (with a reading check + a flag that leads to an edit)
        self.ask(self.anna, "no", fact_id="h1", source=WOOD)
        self.update("remove", "h1", note="Not in paper")
        self.ask(self.anna, "no", kind="made", says=ALBA)

        # Ben has an image-only score
        PlayerScore.objects.update_or_create(
            player=self.ben,
            defaults={"score": 200.0, "viewed": 5, "labelled": 5, "judged": 5, "accuracy": 0.8, "rating": 0.75},
        )
        rnd = GameRound.objects.create(player=self.ben, mode=GameRound.Mode.CLASSIFY, finished_at=timezone.now())
        ga = GameAnswer.objects.create(round=rnd, player=self.ben, mode=GameRound.Mode.CLASSIFY, index=0, roi=make_beetle())
        AnswerPoints.objects.create(answer=ga, points=200.0)

        # All tab includes both Anna (reading) and Ben (images)
        all_rows = game_board.board(period="all", tab="all")
        self.assertEqual({r["player_id"] for r in all_rows}, {self.anna.pk, self.ben.pk})

        # Images tab includes only Ben
        img_rows = game_board.board(period="all", tab="images")
        self.assertEqual([r["player_id"] for r in img_rows], [self.ben.pk])

        # Reading tab includes only Anna with flags_updated and by_kind
        read_rows = game_board.board(period="all", tab="reading")
        self.assertEqual(len(read_rows), 1)
        self.assertEqual(read_rows[0]["player_id"], self.anna.pk)
        self.assertEqual(read_rows[0]["flags_updated"], 1)
        self.assertEqual(read_rows[0]["checks"], 1)
        self.assertEqual(read_rows[0]["checks_right"], 1)
        self.assertTrue(any(k["section"] == "hosts" and k["reading_n"] == 1 for k in read_rows[0]["by_kind"]))

        # HTTP pages render all three tabs cleanly
        for tab in ("all", "images", "reading"):
            resp = self.client.get(reverse("game_leaderboard"), {"tab": tab, "period": "all"})
            self.assertEqual(resp.status_code, 200)
            self.assertContains(resp, 'data-testid="lb-tabs"')
            if tab == "reading":
                self.assertContains(resp, 'data-testid="reading-row-details"')
                self.assertContains(resp, 'data-testid="fact-kind-accuracy"')


class AccuracyByKindTests(ReadingCase):
    """G4: accuracy by kind of fact rendered across report, home, profile, and leaderboard."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.anna)

    def test_accuracy_by_kind_and_pages(self):
        self.settle()
        orig = self.ask(self.anna, "yes", fact_id="h2", source=SCHEDL)
        self.ask(self.anna, "no", kind="made", says=ALBA)
        FactGameAnswer.objects.filter(pk=orig.pk).update(answered_at=timezone.now() - timedelta(days=5))
        rec = fact_game.next_question(self.anna, mode="recall")
        self.say(rec, "yes")

        by_kind = {k["section"]: k for k in fact_game.accuracy_by_kind(self.anna)}
        self.assertEqual(by_kind["hosts"]["reading_n"], 1)
        self.assertEqual(by_kind["hosts"]["reading_ok"], 1)
        self.assertEqual(by_kind["hosts"]["recall_n"], 1)
        self.assertEqual(by_kind["hosts"]["recall_ok"], 1)

        for url in (reverse("game_report"), reverse("game_home"), reverse("game_profile", args=[self.anna.pk])):
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 200)
            self.assertContains(resp, 'data-testid="fact-kind-accuracy"')
            self.assertContains(resp, "Host plants")


class ProgressionRewardsAndExpertiseTests(ReadingCase):
    """G5 (unlocks, daily goal/streak, 15 badges) & G6 (Literature & Complete expertise)."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.anna)

    def test_progressive_unlocks_by_level(self):
        # Level 1: hosts & places unlocked; size (L2), fungi/organisms/group (L3), harder (L4) locked
        u1 = fact_game.unlocks_for(self.anna)
        self.assertEqual(u1["level"], 1)
        self.assertEqual(u1["unlocked_sections"], {"hosts", "places"})
        self.assertFalse(u1["can_pick_group"])
        self.assertFalse(u1["harder"])

        page = self.client.get(reverse("fact_game"))
        self.assertContains(page, "Size (Level 2)")
        self.assertNotContains(page, 'data-testid="fg-group"')

        # Elevate Anna to Level 4 (score + rating)
        PlayerScore.objects.update_or_create(player=self.anna, defaults={"score": 5000.0, "rating": 0.9})
        u4 = fact_game.unlocks_for(self.anna)
        self.assertGreaterEqual(u4["level"], 4)
        self.assertEqual(u4["unlocked_sections"], {"hosts", "places", "fungi", "organisms", "size"})
        self.assertTrue(u4["can_pick_group"])
        self.assertTrue(u4["harder"])

        page4 = self.client.get(reverse("fact_game"))
        self.assertContains(page4, 'data-testid="fg-group"')

    def test_daily_goal_counts_one_source_as_five_beetles_without_touching_image_total(self):
        for fid in ("h1", "h2", "p1", "z1"):
            self.ask(self.anna, "yes", fact_id=fid, source=WOOD if fid != "h2" else SCHEDL)
        prog = game_rewards.progress(self.anna)
        self.assertEqual(prog["today"], 4 * game_rewards.SOURCE_BEETLE_WEIGHT)
        self.assertTrue(prog["goal_met"])
        self.assertEqual(prog["streak"], 1)
        # Image-only total stays 0 so image rank_unlock is unaffected
        self.assertEqual(prog["total"], 0)

    def test_all_new_badges_have_tiers_and_award_properly(self):
        new_keys = {
            "source1", "source10", "source50", "source250", "source_proven",
            "source_flag1", "source_flag10", "recall1", "recall25", "recall_streak10",
            "fact_all_kinds", "fact_hosts25", "fact_places25", "fact_lit_expert", "complete_expert",
        }
        badge_keys = set(game_rewards.BADGES.keys())
        self.assertTrue(new_keys.issubset(badge_keys))
        all_tiered = {k for keys in game_rewards.BADGE_TIERS.values() for k in keys}
        for k in new_keys:
            self.assertIn(k, all_tiered)

        # First checked source earns source1
        self.ask(self.anna, "yes", fact_id="h1", source=WOOD)
        self.assertIn("source1", game_rewards.earned_badges(self.anna))

    def test_literature_expert_separate_from_player_skill_and_complete_expert(self):
        # Prove Anna in Literature for genus Testus (using patched small thresholds for fast unit test)
        with (
            mock.patch.object(fact_game_scores, "trust", return_value=(1, 0.8)),
            mock.patch.object(fact_game_scores, "lit_expert_thresholds", return_value=(2, 1, 0.8)),
        ):
            self.ask(self.anna, "yes", fact_id="h1", source=WOOD)
            self.ask(self.anna, "no", kind="made", says=ALBA)
            fact_game_scores.count_again({self.anna.pk})

        # PlayerFactSkill is populated; PlayerSkill is COMPLETELY untouched (image trust unaffected)
        self.assertTrue(PlayerFactSkill.objects.filter(player=self.anna, rank="genus", branch="Testus", proven=True).exists())
        self.assertFalse(PlayerSkill.objects.filter(player=self.anna).exists())
        self.assertIn("fact_lit_expert", game_rewards.earned_badges(self.anna))

        # Literature expert gets 2x weight in rules.judge (2.0 + 1.0 reaches the 3-reader settling bar)
        stated = fact_game_rules.Stated(0.6, False, 0, 0)
        outcome = fact_game_rules.judge("yes", "real", stated, [(True, 2.0), (True, 1.0)], "")
        self.assertEqual(outcome.settled, "readers")
        self.assertTrue(outcome.says)

        # Complete expert requires Naming + Distinction + Literature in the same group (genus Testus -> child rank species)
        self.assertEqual(fact_game.complete_experts(self.anna), [])
        PlayerSkill.objects.create(player=self.anna, rank="species", branch="Testus", judged=20, correct=19, proven=True)
        with mock.patch.object(game_trust, "distinction_experts", return_value=[("species", "Testus")]):
            comp = fact_game.complete_experts(self.anna)
            self.assertEqual(comp, [{"rank": "genus", "branch": "Testus"}])
            self.assertIn("complete_expert", game_rewards.earned_badges(self.anna))

            for url in (
                reverse("game_profile", args=[self.anna.pk]),
                reverse("game_expertise"),
                reverse("game_report"),
            ):
                resp = self.client.get(url)
                self.assertEqual(resp.status_code, 200)
                self.assertContains(resp, "Literature expert in")
                self.assertContains(resp, "Complete expert in")
                self.assertContains(resp, "Testus")
