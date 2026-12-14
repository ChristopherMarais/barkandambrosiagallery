"""
The AI judged like a player, and Find Them All taps on unchecked beetles scored by agreement (owner, 2026-12-01).

A player tapped four Scolytinae in Find Them All and was credited for two: the other two (one the players called
Scolytinae, one the AI did) were "recorded, never scored". Now such a tap earns like a name on the beetle, by
agreement, and the AI is a judge like a player: fully where its record for that name meets the Naming expert rule,
otherwise by the Elo-like curve on its rating against the player's, so the more it has proven, the more agreeing
with it earns.
"""
from unittest import mock

from django.test import TestCase, override_settings

from beetlesgallery.beetles_app import game, game_grid_ladder as ladder, game_reference, game_scoring, game_tuning
from beetlesgallery.beetles_app.models import AnswerPoints, GameAnswer, GameRound
from beetlesgallery.beetles_app.test_grid_builders import GridCase

PROVEN = {("IBBI", "genus", "xyleborus"): (20, 20)}   # right every time it was sure: a Naming expert's record


class ModelWeightTests(TestCase):
    """Judges.model_weight: three players rated 0.5, 0.7 and 0.9 (the median 0.7), each with 20 judged answers."""

    def setUp(self):
        self.judges = game_scoring.Judges({1: (0.5, 0.6, 20), 2: (0.7, 0.8, 20), 3: (0.9, 0.95, 20)})

    def test_a_record_that_meets_the_naming_expert_rule_counts_fully(self):
        self.assertEqual(self.judges.model_weight(10, 10, player_id=3), 1.0)
        self.assertEqual(self.judges.model_weight(19, 20, player_id=3), 1.0)   # 95%: GAME_REF_MODEL_MIN_PRECISION

    def test_the_ais_bar_is_higher_than_a_persons(self):
        # 90% makes a person a Naming expert, but not the AI: it counts on the curve instead (owner, 2026-12-01)
        self.assertLess(self.judges.model_weight(18, 20, player_id=3), 1.0)
        with override_settings(GAME_REF_MODEL_MIN_PRECISION=0.5):   # never below a person's bar
            self.assertLess(self.judges.model_weight(17, 20, player_id=3), 1.0)

    def test_otherwise_it_counts_like_a_judge_by_the_elo_like_curve(self):
        weak, strong = self.judges.model_weight(17, 20, 1), self.judges.model_weight(17, 20, 3)   # 85%: not proven
        self.assertTrue(0 < strong < 0.5 < weak < 1, (weak, strong))
        rating = game_scoring.wilson(17, 20)
        self.assertAlmostEqual(weak, 1 / (1 + 2.718281828 ** (-(rating - 0.5) / 0.1)), places=4)

    def test_below_a_judges_bar_it_counts_for_nothing(self):
        self.assertEqual(self.judges.model_weight(8, 9, 1), 0.0)     # fewer sure calls than a judge's answers
        self.assertEqual(self.judges.model_weight(12, 20, 1), 0.0)   # a rating under the judges' median
        self.assertEqual(self.judges.model_weight(0, 0, 1), 0.0)

    def test_more_proven_counts_more(self):
        weights = [self.judges.model_weight(right, 20, 1) for right in (14, 15, 16, 17, 18)]
        self.assertEqual(weights, sorted(weights))


@override_settings(GAME_POINTS_PARTICIPATION=0.0)
class FindThemAllTapTests(GridCase):
    """Find Them All at genus, Xyleborus: validated affinis (members) and Xylosandrus (not), and one unchecked beetle."""

    def setUp(self):
        super().setUp()
        self.open = self.unknown["affinis"][0]

    def answer(self, picks, unknown_first=True):
        members, others = self.known["affinis"][:3], self.known["crassiusculus"][:4]
        tiles = [self.open, *members, *others] if unknown_first else [*members, *others]
        rnd = GameRound.objects.create(player=self.user, mode="select", items=[])
        return GameAnswer.objects.create(
            round=rnd, player=self.user, mode="select", index=0, roi=tiles[0], is_check=True, picks=picks,
            tiles=[str(t.id) for t in tiles], grid_rank="genus", grid_step=ladder.step_for(9, "genus", game_key="select"),
            grid_group=game.lineage(self.taxa["affinis"], "genus"))

    def points(self, answer):
        game_scoring.score_new_answer(answer)
        return AnswerPoints.objects.get(answer=answer)

    def test_a_tap_the_proven_ai_agrees_with_earns_its_share(self):
        self.predict(self.open, 0.97, genus={"value": "Xyleborus", "confidence": 0.97})
        without = self.points(self.answer([0, 1, 2], unknown_first=False))   # the same three members, no unchecked tap
        GameAnswer.objects.all().delete()
        with mock.patch.object(game_reference, "model_precision", return_value=PROVEN):
            row = self.points(self.answer([0, 1, 2, 3]))
        self.assertEqual(row.basis, AnswerPoints.Basis.TRUTH)
        share = row.detail["share"]
        self.assertAlmostEqual(row.points - without.points, 0.6 * share, places=2)   # GAME_POINTS_REFERENCE_CAP
        vote = row.detail["votes"]["0"]
        self.assertEqual((vote["reference"]["genus"]["source"], vote["reference"]["genus"]["weight"]), ("model", 1.0))

    def test_an_unproven_ai_earns_nothing_and_a_disagreeing_one_costs_nothing(self):
        self.predict(self.open, 0.97, genus={"value": "Xyleborus", "confidence": 0.97})
        with mock.patch.object(game_reference, "model_precision", return_value={("IBBI", "genus", "xyleborus"): (2, 5)}):
            unproven = self.points(self.answer([0, 1]))
        self.assertEqual(unproven.detail["votes"]["0"]["points"], 0.0)
        GameAnswer.objects.all().delete()
        self.open.predictions.all().delete()
        self.predict(self.open, 0.97, genus={"value": "Xylosandrus", "confidence": 0.97})
        with mock.patch.object(game_reference, "model_precision", return_value={("IBBI", "genus", "xylosandrus"): (20, 20)}):
            against = self.points(self.answer([0, 1]))
        self.assertEqual(against.detail["votes"]["0"]["points"], 0.0)   # never below zero
        self.assertFalse(against.detail["votes"]["0"]["reference"]["genus"]["match"])

    def test_a_grid_of_only_unchecked_taps_is_scored_by_agreement(self):
        tiles = self.unknown["affinis"][:2]
        for roi in tiles:
            self.predict(roi, 0.97, genus={"value": "Xyleborus", "confidence": 0.97})
        rnd = GameRound.objects.create(player=self.user, mode="select", items=[])
        answer = GameAnswer.objects.create(
            round=rnd, player=self.user, mode="select", index=0, roi=tiles[0], is_check=False, picks=[0, 1],
            tiles=[str(t.id) for t in tiles], grid_rank="genus", grid_group=game.lineage(self.taxa["affinis"], "genus"))
        with mock.patch.object(game_reference, "model_precision", return_value=PROVEN):
            row = self.points(answer)
        self.assertEqual(row.basis, AnswerPoints.Basis.CONSENSUS)
        self.assertAlmostEqual(row.points, 0.6 * row.detail["worth"], places=2)   # each tap 0.6 of half the grid

    def test_the_review_shows_what_each_unchecked_tap_earned(self):
        self.predict(self.open, 0.97, genus={"value": "Xyleborus", "confidence": 0.97})
        with mock.patch.object(game_reference, "model_precision", return_value=PROVEN):
            answer = self.answer([0, 1])
            row = self.points(answer)
            from beetlesgallery.beetles_app import game_answer_review
            tile = game_answer_review.review(answer, {"mode": "select"})["grid"]["tiles"][0]
        self.assertEqual(tile["state"], "vote")
        self.assertAlmostEqual(tile["points"], row.detail["votes"]["0"]["points"], places=2)

    def test_flagging_the_member_never_makes_wrong_taps_free(self):
        # a grid whose only validated member was flagged: wrong taps keep it unscored, unchecked taps earn nothing
        self.predict(self.open, 0.97, genus={"value": "Xyleborus", "confidence": 0.97})
        member, other = self.known["affinis"][0], self.known["crassiusculus"][0]
        rnd = GameRound.objects.create(player=self.user, mode="select", items=[])
        answer = GameAnswer.objects.create(
            round=rnd, player=self.user, mode="select", index=0, roi=member, is_check=True, picks=[1, 2], flagged=[0],
            tiles=[str(t.id) for t in (member, other, self.open)], grid_rank="genus",
            grid_group=game.lineage(self.taxa["affinis"], "genus"))
        with mock.patch.object(game_reference, "model_precision", return_value=PROVEN):
            row = self.points(answer)
        self.assertEqual((row.points, row.basis), (0.0, AnswerPoints.Basis.NONE))

    def test_a_retry_halves_the_unchecked_taps_shown_too(self):
        self.predict(self.open, 0.97, genus={"value": "Xyleborus", "confidence": 0.97})
        with mock.patch.object(game_reference, "model_precision", return_value=PROVEN):
            first = self.points(self.answer([0, 1]))
            GameAnswer.objects.all().delete()
            answer = self.answer([0, 1])
            GameAnswer.objects.filter(id=answer.id).update(is_retry=True)
            answer.refresh_from_db()
            again = self.points(answer)
        self.assertAlmostEqual(again.detail["votes"]["0"]["points"], first.detail["votes"]["0"]["points"] / 2, places=2)

    def test_tapping_every_beetle_still_loses(self):
        for size in (4, 9, 16, 25):
            with self.subTest(size=size):
                self.assertLess(game_tuning.select_tap_all(size), 0)
