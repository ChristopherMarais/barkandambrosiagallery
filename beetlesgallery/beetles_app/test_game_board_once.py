"""
After every batch the points of many answers are counted again. The boards are then forgotten once, not again for each answer: that
took most of the worker's time, while the next player waited for a batch.
"""
from unittest import mock

from beetlesgallery.beetles_app import game_board, game_scoring
from beetlesgallery.beetles_app.models import AnswerPoints
from beetlesgallery.beetles_app.test_game import AFFINIS, TrustCase


class BoardsForgottenOnceTests(TrustCase):
    def times_forgotten(self, more_answers):
        for _ in range(more_answers):
            self.answer(self.user, self.roi(self.t_affinis))
        game_scoring.recompute([self.user.pk])   # now each answer has points, which the next time takes away first
        with mock.patch.object(game_board, "forget_board_cache") as forget, self.captureOnCommitCallbacks(execute=True):
            game_scoring.recompute([self.user.pk])
        self.assertEqual(AnswerPoints.objects.filter(answer__player=self.user).count(), self.user.game_answers.count())
        return forget.call_count

    def test_as_often_for_many_answers_as_for_one(self):
        self.assertEqual([self.times_forgotten(1), self.times_forgotten(11)], [2, 2])   # at once, and after the commit

    def test_the_board_shows_the_new_points(self):
        with self.settings(GAME_BOARD_CACHE_SECONDS=60):
            game_scoring.recompute([self.user.pk])
            self.assertEqual(game_board.board(period="all", sort="score"), [])   # stored for a minute
            self.answer(self.user, self.roi(self.t_affinis), **AFFINIS)
            game_scoring.recompute([self.user.pk])
            self.assertEqual([row["score"] > 0 for row in game_board.board(period="all", sort="score")], [True])

    def test_only_until_the_work_is_done_or_fails(self):
        self.answer(self.user, self.roi(self.t_affinis))
        game_scoring.recompute([self.user.pk])
        with self.assertRaises(ValueError), game_board.forget_once():
            with game_board.forget_once():
                pass
            with mock.patch.object(game_board, "forget_board_cache") as forget:
                AnswerPoints.objects.all().delete()   # still inside the first one
            self.assertFalse(forget.called)
            raise ValueError
        game_scoring.recompute([self.user.pk])
        with mock.patch.object(game_board, "forget_board_cache") as forget:
            AnswerPoints.objects.all().delete()       # by itself: at once, as before
        self.assertTrue(forget.called)
