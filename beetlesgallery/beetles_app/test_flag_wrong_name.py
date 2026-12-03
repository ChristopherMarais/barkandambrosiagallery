"""
A player's feedback: a photo in play can show the wrong beetle, and there was no way to say so while playing. Once a
beetle is answered (the review after the answer, and Back) its Flag also offers "The name looks wrong"; any Flag can
carry a short note (e.g. "this one is Platypodinae"), kept with the report for the curators.
"""
from django.test import override_settings
from django.urls import reverse

from beetlesgallery.beetles_app import game
from beetlesgallery.beetles_app.game_views import REPORT_NOTE_MAX
from beetlesgallery.beetles_app.models import GameAnswer, GameReport, GameRound
from beetlesgallery.beetles_app.test_game import GameCase
from beetlesgallery.beetles_app.test_grid_builders import GridCase, at
from beetlesgallery.beetles_app import game_grid_ladder as ladder


class FeedCase(GameCase):
    def setUp(self):
        super().setUp()
        for taxon in (self.t_affinis, self.t_ferr, self.t_plat) * 3:
            self.roi(taxon)
            self.roi(taxon, validated=False)
        self.client.force_login(self.user)
        self.data = self.post("game_start", {"mode": "mixed"}).json()
        self.rnd = game.GameRound.objects.get(id=self.data["round"])
        self.index = self.data["item"]["index"]

    def report(self, **body):
        return self.post("game_report_item", dict({"round": self.data["round"], "index": self.index, "image": 0,
                                                   "reason": "wrong_label"}, **body))

    def answer(self):
        res = self.post("game_answer", {"index": self.index, "skipped": True}, self.data["round"])
        self.assertEqual(res.status_code, 200, res.content)


class WrongNameTests(FeedCase):
    def test_not_before_answering(self):
        self.assertEqual(self.report().status_code, 400)   # the names aren't on screen yet
        self.assertFalse(GameReport.objects.exists())

    def test_after_answering_with_a_note(self):
        self.answer()
        res = self.report(note="  this one is Platypodinae  ")
        self.assertEqual(res.status_code, 200, res.content)
        report = GameReport.objects.get()
        self.assertEqual((report.reason, report.note, report.status), ("wrong_label", "this one is Platypodinae", "open"))
        self.assertEqual(report.answer, GameAnswer.objects.get(round=self.rnd, index=self.index))
        self.assertEqual(res.json()["reason"], "The name looks wrong")

    def test_the_answer_is_held_like_any_report(self):
        self.answer()
        ans = GameAnswer.objects.get(round=self.rnd, index=self.index)
        ans.is_check = True
        ans.save(update_fields=["is_check"])
        self.report()
        ans.refresh_from_db()
        self.assertTrue(ans.score_hold)

    def test_unknown_reasons_still_refused(self):
        self.answer()
        self.assertEqual(self.report(reason="nope").status_code, 400)


class NoteTests(FeedCase):
    def test_a_note_with_another_reason_before_answering(self):
        res = self.report(reason="other", note="Photos of two different beetles")
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(GameReport.objects.get().note, "Photos of two different beetles")

    def test_a_long_note_is_cut_and_odd_ones_dropped(self):
        self.report(reason="other", note="x" * (REPORT_NOTE_MAX + 50))
        self.assertEqual(len(GameReport.objects.get().note), REPORT_NOTE_MAX)
        GameReport.objects.all().delete()
        self.report(reason="bad_image", note={"not": "text"})
        self.assertEqual(GameReport.objects.get().note, "")


class MenuTests(FeedCase):
    def test_the_menu_has_a_note_and_a_hidden_wrong_name(self):
        page = self.client.get(reverse("game_play", args=["mixed"])).content.decode()
        start = page.index('<div id="report-menu"')
        menu = page[start:page.index("</button>", page.index('data-reason="other"', start))]
        self.assertIn('id="report-note"', menu)
        self.assertIn(f'maxlength="{REPORT_NOTE_MAX}"', menu)
        self.assertIn('placeholder="Note, e.g. this one is Platypodinae"', menu)
        self.assertIn('class="report-reason hidden block', menu)
        self.assertIn('data-reason="wrong_label" data-review-only', menu)
        self.assertIn("Photos of different beetles, or anything else", menu)   # under "Something else"
        # shown only for an answered beetle, and the note goes with whichever reason is tapped
        self.assertIn('querySelectorAll("[data-review-only]").forEach((b) => b.classList.toggle("hidden", !target.review));', page)
        self.assertEqual(page.count("reason: btn.dataset.reason, note });"), 2)


@override_settings(GAME_POINTS_PARTICIPATION=0.0)
class GridWrongNameTests(GridCase):
    def test_a_tile_of_an_answered_grid(self):
        at(self.user, "odd", ladder.step_for(9, "species", game_key="odd"))
        res = self.post("game_start", {"mode": "odd"})
        self.assertEqual(res.status_code, 200, res.content)
        rnd = GameRound.objects.get(id=res.json()["round"])
        index = res.json()["item"]["index"]
        body = {"round": str(rnd.id), "index": index, "image": 3, "reason": "wrong_label", "note": "a Platypodinae"}
        self.assertEqual(self.post("game_report_item", body).status_code, 400)
        self.assertEqual(self.post("game_answer", {"index": index, "skipped": True}, rnd.id).status_code, 200)
        res = self.post("game_report_item", body)
        self.assertEqual(res.status_code, 200, res.content)
        report = GameReport.objects.get()
        self.assertEqual((report.reason, report.note, str(report.roi_id)), ("wrong_label", "a Platypodinae",
                                                                           str(rnd.items[index]["tiles"][3])))
