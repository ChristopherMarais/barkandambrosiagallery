"""The leaderboard (score, accuracy, beetles seen; search; this week; per branch) and player profiles."""
from django.urls import reverse

from beetlesgallery.beetles_app import game_board
from beetlesgallery.beetles_app.models import PlayerScore, PlayerSkill
from beetlesgallery.beetles_app.test_game_scoring import ScoringCase


class BoardTests(ScoringCase):
    def setUp(self):
        super().setUp()
        self.ann = self.player("ann")
        self.bob = self.player("bob")
        self.cy = self.player("cy")
        PlayerScore.objects.create(player=self.ann, score=500, rating=0.6, accuracy=0.6, judged=40, viewed=50)
        PlayerScore.objects.create(player=self.bob, score=200, rating=0.8, accuracy=0.9, judged=40, viewed=90)
        PlayerScore.objects.create(player=self.cy, score=900, rating=0.3, accuracy=0.5, judged=3, viewed=20)

    def names(self, rows):
        return [r["username"] for r in rows]

    def test_it_sorts_by_score_either_games_accuracy_or_beetles_seen(self):
        from collections import defaultdict
        from unittest import mock

        def stats(classify, pair):
            return {"classify": {"accuracy": classify}, "pair": {"accuracy": pair}}
        by_game = defaultdict(lambda: stats(None, None), {
            self.ann.id: stats(0.9, 0.4), self.bob.id: stats(0.6, 0.95), self.cy.id: stats(None, 0.7)})
        with mock.patch.object(game_board, "mode_stats", return_value=by_game):
            self.assertEqual(self.names(game_board.board(period="all")), ["cy", "ann", "bob"])
            # cy has too few judged identifications for an accuracy, so goes last on that board
            self.assertEqual(self.names(game_board.board(sort="identification", period="all")), ["ann", "bob", "cy"])
            self.assertEqual(self.names(game_board.board(sort="similarity", period="all")), ["bob", "cy", "ann"])
            self.assertEqual(self.names(game_board.board(sort="viewed", period="all")), ["bob", "ann", "cy"])
            self.assertIsNone(game_board.board(period="all")[0]["id_accuracy"])

    def test_identification_and_similarity_are_counted_apart(self):
        from beetlesgallery.beetles_app.test_game_scoring import AFFINIS
        for _ in range(10):
            self.answer(self.ann, self.roi(self.t_affinis), AFFINIS)
        from beetlesgallery.beetles_app import game_scoring
        game_scoring.recompute([self.ann.id])
        stats = game_board.mode_stats([self.ann.id])[self.ann.id]
        self.assertEqual((stats["classify"]["accuracy"], stats["pair"]["accuracy"]), (1.0, None))
        self.assertGreater(stats["classify"]["points"], 0)
        self.client.force_login(self.ann)
        page = self.client.get("/game/leaderboard/?sort=accuracy").content.decode()   # old links still work
        self.assertIn('value="identification" selected', page)
        self.assertIn("Similarity", page)
        self.assertIn('data-testid="game-split"', self.client.get("/game/").content.decode())

    def test_it_can_be_searched(self):
        self.assertEqual(self.names(game_board.board(q="BO", period="all")), ["bob"])

    def test_players_who_have_not_played_are_left_out(self):
        PlayerScore.objects.create(player=self.player("idle"), score=0, viewed=0)
        self.assertNotIn("idle", self.names(game_board.board(period="all")))

    def test_the_branch_board_ranks_experts_in_one_part_of_the_tree(self):
        PlayerSkill.objects.create(player=self.ann, rank="species", branch="Xyleborus", correct=18, judged=20, lower_bound=0.7)
        PlayerSkill.objects.create(player=self.bob, rank="species", branch="Xyleborus", correct=30, judged=30, lower_bound=0.92, proven=True)
        PlayerSkill.objects.create(player=self.cy, rank="species", branch="Xyleborus", correct=2, judged=2, lower_bound=0.2)
        rows = game_board.branch_board("genus", "xyleborus")
        self.assertEqual(self.names(rows), ["bob", "ann"])   # cy has too few answers there
        self.assertTrue(rows[0]["is_expert"])
        self.assertEqual(game_board.branch_board("species", "x"), [])

    def test_the_leaderboard_page_links_names_to_profiles(self):
        self.client.force_login(self.ann)
        page = self.client.get(reverse("game_leaderboard"), {"sort": "viewed", "q": "a", "period": "all"}).content.decode()
        self.assertIn(f'{reverse("game_leaderboard")}#stats-personal', page)
        self.assertNotIn(">bob<", page)
        self.answer(self.bob, self.roi(self.t_affinis))
        week_board = self.client.get(reverse("game_leaderboard"), {"period": "week"}).content.decode()
        self.assertIn(reverse("game_profile", args=[self.bob.id]), week_board)
        home = self.client.get(reverse("game_home")).content.decode()
        self.assertIn(reverse("game_leaderboard"), home)

    def test_the_branch_filter_on_the_page(self):
        from datetime import timedelta

        from django.utils import timezone

        from beetlesgallery.beetles_app.models import AnswerPoints, GameAnswer
        from beetlesgallery.beetles_app.test_game import AFFINIS
        from beetlesgallery.beetles_app.test_game_scoring import PLAT

        # bob scores in Xyleborus (this week), ann scores in Platypus (this week), cy scores in Xyleborus (last month)
        bob_ans = self.answer(self.bob, self.roi(self.t_affinis), AFFINIS)
        AnswerPoints.objects.create(answer=bob_ans, points=45)
        ann_ans = self.answer(self.ann, self.roi(self.t_plat), PLAT)
        AnswerPoints.objects.create(answer=ann_ans, points=60)
        cy_ans = self.answer(self.cy, self.roi(self.t_affinis), AFFINIS)
        GameAnswer.objects.filter(pk=cy_ans.pk).update(answered_at=timezone.now() - timedelta(days=40))
        AnswerPoints.objects.create(answer=cy_ans, points=90)
        PlayerSkill.objects.create(player=self.bob, rank="species", branch="Xyleborus", correct=30, judged=30, lower_bound=0.92, proven=True)

        self.client.force_login(self.ann)
        week_res = self.client.get(reverse("game_leaderboard"), {"rank": "genus", "branch": "Xyleborus", "period": "week"})
        self.assertEqual(self.names(week_res.context["rows"]), ["bob"])
        self.assertTrue(week_res.context["rows"][0]["is_expert"])

        all_res = self.client.get(reverse("game_leaderboard"), {"rank": "genus", "branch": "Xyleborus", "period": "all"})
        self.assertEqual(self.names(all_res.context["rows"]), ["cy", "bob"])
        self.assertFalse(all_res.context["rows"][0]["is_expert"])
        self.assertTrue(all_res.context["rows"][1]["is_expert"])

        html = week_res.content.decode()
        self.assertNotIn(">Specialists</h2>", html)
        self.assertIn('data-testid="taxon-filter"', html)
        self.assertIn("&rank=genus&branch=Xyleborus", html)   # period tabs keep the active taxon filter

    def test_taxon_filter_works_for_reading_tab(self):
        from django.utils import timezone

        from beetlesgallery.beetles_app.fact_game_models import FactGameAnswer

        now = timezone.now()
        FactGameAnswer.objects.create(
            player=self.bob, question="q1", subject=f"species:{self.t_affinis.valid_species_id}",
            section="hosts", predicate="has_host", source_id="s1", choice="yes",
            points=15, source_shown=True, proof=True, answered_at=now,
        )
        FactGameAnswer.objects.create(
            player=self.ann, question="q2", subject=f"species:{self.t_plat.valid_species_id}",
            section="hosts", predicate="has_host", source_id="s2", choice="yes",
            points=30, source_shown=True, proof=True, answered_at=now,
        )
        rows = game_board.board(tab="reading", period="all", taxon=("genus", "Xyleborus"))
        self.assertEqual(self.names(rows), ["bob"])
        self.assertEqual(rows[0]["score"], 15)

    def test_a_profile_shows_level_score_and_expertise(self):
        PlayerSkill.objects.create(player=self.bob, rank="species", branch="Xyleborus", correct=30, judged=30, lower_bound=0.92, proven=True)
        self.client.force_login(self.ann)
        response = self.client.get(reverse("game_profile", args=[self.bob.id]))
        page = response.content.decode()
        self.assertIn("bob", page)
        self.assertIn("Xyleborus", page)
        self.assertEqual(response.context["p"]["level"]["name"], "Pupa")
        self.assertEqual(self.client.get(reverse("game_profile", args=[99999])).status_code, 404)

    def test_pages_need_a_login(self):
        for url in (reverse("game_leaderboard"), reverse("game_profile", args=[self.ann.id])):
            self.assertEqual(self.client.get(url).status_code, 302)
