"""
Odd One Out: picking more than asked, and a zoomed beetle that couldn't be picked (player report, 2026-12-01).

"Which 2 are a different subfamily?" sometimes shows three: the third is usually a beetle nobody has validated (an AI
one) whose name is wrong. The player may now pick it too: Submit opens once the asked number is picked, a pick past them
on an AI beetle is a vote that it isn't of the group, and on a validated beetle of the group it costs as any wrong pick.
And a scroll over the grid zoomed beetles unseen, after which a tap on one did nothing: the game looked hung with one
of two picked.
"""
import uuid
from pathlib import Path

from django.conf import settings
from django.test import override_settings

from beetlesgallery.beetles_app import game, game_grid_ladder as ladder, game_scoring
from beetlesgallery.beetles_app.models import AnswerPoints, GameAnswer, GameRound
from beetlesgallery.beetles_app.test_grid_builders import GridCase, at

PAGE = Path(settings.BASE_DIR, "beetlesgallery", "templates", "beetles", "game_play.html")


class ExtraPickFeedTests(GridCase):
    def start(self):
        at(self.user, "odd", ladder.step_for(9, "species", 2))
        res = self.post("game_start", {"mode": "odd"})
        self.assertEqual(res.status_code, 200, res.content)
        self.rnd, self.item = GameRound.objects.get(id=res.json()["round"]), res.json()["item"]
        grid = self.rnd.items[self.item["index"]]
        self.odd_places = [grid["tiles"].index(t) for t in grid["odds"]]
        tiles = game.Beetles.objects.in_bulk([*grid["tiles"]])
        self.validated_rest = [i for i, t in enumerate(grid["tiles"])
                               if i not in self.odd_places and tiles[uuid.UUID(t)].bbox_is_validated]

    def answer(self, picks):
        return self.post("game_answer", {"picks": picks, "index": self.item["index"]}, self.rnd.id)

    def test_a_third_pick_is_taken(self):
        self.start()
        res = self.answer([*self.odd_places, self.validated_rest[0]])
        self.assertEqual(res.status_code, 200, res.content)
        answer = GameAnswer.objects.get()
        self.assertEqual(len(answer.picks), 3)
        self.assertEqual((answer.is_check, answer.correct_species), (True, False))   # a group member picked: wrong

    def test_fewer_than_asked_is_still_refused(self):
        self.start()
        res = self.answer([self.odd_places[0]])
        self.assertEqual((res.status_code, res.json()["error"]), (400, "Please pick 2 beetles."))
        self.assertFalse(GameAnswer.objects.exists())


@override_settings(GAME_POINTS_PARTICIPATION=0.0)
class ExtraPickScoringTests(GridCase):
    """Nine beetles: six validated Xyleborus affinis (0-5), one AI beetle (6), the two odd ones (7, 8)."""

    def answer(self, picks):
        self.unknown_beetle = self.unknown["cylindrus"][0]
        tiles = [*self.known["affinis"][:6], self.unknown_beetle, self.known["cylindrus"][0],
                 self.known["parallelus"][0]]
        rnd = GameRound.objects.create(player=self.user, mode="odd", items=[])
        answer = GameAnswer.objects.create(
            round=rnd, player=self.user, mode="odd", index=0, roi=tiles[picks[0]], roi_b=tiles[7], is_check=True,
            picks=sorted(picks), tiles=[str(t.id) for t in tiles], grid_rank="species",
            grid_step=ladder.step_for(9, "species", 2), grid_group=game.lineage(self.taxa["affinis"], "species"))
        game_scoring.score_new_answer(answer)
        return answer, AnswerPoints.objects.get(answer=answer)

    def test_both_found_and_an_ai_beetle_too_scores_as_both_found(self):
        _, both = self.answer([7, 8])
        GameAnswer.objects.all().delete()
        answer, extra = self.answer([6, 7, 8])
        grid = game.score_odd_grid([game.Beetles.objects.get(id=t) for t in answer.tiles], answer.picks, "species",
                                   answer.grid_group)
        self.assertIs(game.odd_verdict(grid), True)
        self.assertEqual(extra.basis, AnswerPoints.Basis.TRUTH)
        self.assertEqual(extra.detail["share"], both.detail["share"])   # the extra pick doesn't thin the right ones
        self.assertGreaterEqual(extra.points, both.points)              # and costs nothing: it is a vote
        self.assertIn("6", extra.detail["votes"])
        self.assertEqual(ladder.outcome(answer), ladder.GOOD)

    def test_the_extra_pick_says_the_ai_beetle_is_not_of_the_group(self):
        answer, _ = self.answer([6, 7, 8])
        self.assertIn(self.unknown_beetle.id, [r for r, _, _ in game.grid_exclusions(answer)])
        self.assertEqual(game.tap_votes([self.unknown_beetle.id]), [])   # picked, so not counted as one of the group

    def test_an_extra_pick_on_a_validated_member_costs(self):
        _, extra = self.answer([0, 7, 8])
        share = extra.detail["share"]
        self.assertAlmostEqual(extra.points, share * (2 - game_scoring.wrong_cost()), places=2)
        self.assertFalse(extra.detail["right"])

    def test_picking_every_beetle_loses(self):
        _, everything = self.answer(list(range(9)))
        self.assertLess(everything.points, 0)

    def test_exactly_the_asked_number_scores_as_before(self):
        for picks in ([7, 8], [0, 7], [6, 7]):
            with self.subTest(picks=picks):
                GameAnswer.objects.all().delete()
                answer, row = self.answer(picks)
                self.assertEqual(row.detail["share"], round(row.detail["worth"] / 2, 3))


class PageTests(GridCase):
    def setUp(self):
        super().setUp()
        self.html = PAGE.read_text(encoding="utf-8")

    def test_the_question_and_the_hint_say_at_least(self):
        self.assertIn('"At least " + (n > 1 ? n + " are" : "one is") + " a different " + rank + ". Which?"', self.html)
        self.assertIn('return "Pick at least " + (oddWant > 1 ? oddWant : "one") + ".";', self.html)
        self.assertIn("Select the ones that don't, at least as many as the question says", self.html)

    def test_submit_opens_at_the_asked_number_and_more_may_be_picked(self):
        self.assertIn('MODE === "odd" ? oddPicks.size >= oddWant', self.html)
        self.assertIn("if (oddPicks.has(i)) oddPicks.delete(i); else oddPicks.add(i);", self.html)
        self.assertNotIn("capped at the number to find", self.html)
        self.assertIn('const multiPick = () => MODE === "select" || MODE === "odd";', self.html)

    def test_a_scroll_never_zooms_a_grid_beetle_and_a_tap_on_a_zoomed_one_picks_it(self):
        self.assertIn("if (immediate && !e.ctrlKey) return;", self.html)   # a trackpad pinch still zooms
        self.assertIn("if (z > 1) { z = 1; tx = 0; ty = 0; update(true); }", self.html)
        self.assertNotIn("if (immediate) { if (z === 1) onTap(); return; }", self.html)
