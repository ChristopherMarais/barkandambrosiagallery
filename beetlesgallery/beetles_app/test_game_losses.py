"""Where players lose points on validated beetles, so they can learn (game_feedback.answer_losses / loss_summary)."""
from django.urls import reverse

from beetlesgallery.beetles_app import game, game_feedback
from beetlesgallery.beetles_app.models import GameAnswer
from beetlesgallery.beetles_app.test_game import AFFINIS
from beetlesgallery.beetles_app.test_game_scoring import PLAT, ScoringCase


class AnswerLossTests(ScoringCase):
    def losses(self, fields, **kw):
        ans = self.answer(self.user, self.roi(self.t_affinis), fields, **kw)
        self.points(ans)
        return game_feedback.answer_losses(GameAnswer.objects.select_related("points").get(pk=ans.pk))

    def test_fully_right_loses_nothing(self):
        loss = self.losses(AFFINIS)
        self.assertEqual((loss["earned"], loss["lost"]), (15.0, 0.0))
        self.assertEqual({c["state"] for c in loss["ranks"].values()}, {"right"})

    def test_a_wrong_species_shows_what_it_was_worth_and_the_penalty(self):
        loss = self.losses(dict(AFFINIS, species="nope"))
        species = loss["ranks"]["species"]
        self.assertEqual(species["state"], "wrong")
        self.assertAlmostEqual(species["lost"], 8 + 8 * 7 / 3, delta=0.06)   # what it was worth, and k times that
        self.assertAlmostEqual(loss["earned"], -11.7)

    def test_stopping_early_is_points_left_on_the_table(self):
        loss = self.losses(dict(AFFINIS, species=""))
        self.assertEqual(loss["ranks"]["species"], {"state": "stopped", "points": 0.0, "lost": 8.0})

    def test_a_wrong_subfamily_makes_everything_below_wrong_too(self):
        loss = self.losses(PLAT)
        self.assertEqual([loss["ranks"][r]["state"] for r in game.RANKS], ["wrong", "after", "after", "after"])
        self.assertAlmostEqual(loss["lost"], 15 + 35, delta=0.06)   # shown to one decimal

    def test_only_validated_beetles_count(self):
        ans = self.answer(self.user, self.roi(self.t_affinis, validated=False), AFFINIS)
        self.points(ans)
        self.assertIsNone(game_feedback.answer_losses(GameAnswer.objects.get(pk=ans.pk)))


class SummaryTests(ScoringCase):
    def test_the_worst_rank_comes_first_with_a_tip(self):
        for fields in (dict(AFFINIS, species="nope"), dict(AFFINIS, species="nope"), AFFINIS):
            self.points(self.answer(self.user, self.roi(self.t_affinis), fields))
        summary = game_feedback.loss_summary(GameAnswer.objects.filter(player=self.user).select_related("points"))
        self.assertEqual(summary["answers"], 3)
        first = summary["ranks"][0]
        self.assertEqual((first["rank"], first["right"], first["wrong"]), ("species", 1, 2))
        self.assertIn("species", summary["tip"])
        self.assertEqual(len(summary["by_mode"]), 1)
        mode_row = summary["by_mode"][0]
        self.assertEqual(mode_row["key"], "classify")
        self.assertEqual(mode_row["name"], "Naming")
        self.assertEqual(mode_row["share_pct"], 100)
        self.assertEqual(mode_row["bar_width_pct"], 100)
        self.assertTrue(mode_row["is_top"])

    def test_the_review_and_performance_pages_show_it(self):
        ans = self.answer(self.user, self.roi(self.t_affinis), dict(AFFINIS, species=""))
        self.points(ans)
        game.finish_round(ans.round)
        self.client.force_login(self.user)
        review = self.client.get(reverse("game_round_review", args=[ans.round_id])).content.decode()
        self.assertIn("Where you lost points", review)
        self.assertIn('data-testid="losses-by-mode"', review)
        self.assertIn('data-testid="loss-mode-classify"', review)
        # Round review sidebar omits cramped horizontal bars and shows numbers directly
        self.assertNotIn('data-testid="loss-bar-classify"', review)
        self.assertIn('data-testid="losses-info-btn"', review)
        self.assertEqual(review.count('<dialog id="losses-info-dialog"'), 1)
        self.assertNotIn('data-testid="losses-worst-mode"', review)
        self.assertNotIn("You often stopped before", review)
        self.assertIn('"losses"', review)   # each item carries its breakdown for the page script
        report = self.client.get(reverse("game_report")).content.decode()
        self.assertIn("Where you lost points", report)
        self.assertIn('data-testid="losses-by-mode"', report)
        self.assertIn('bg-red-700" data-testid="loss-bar-classify"', report)
        self.assertIn('data-testid="losses-info-btn"', report)
        self.assertEqual(report.count('<dialog id="losses-info-dialog"'), 1)
        self.assertIn("last 30 days", report)

    def test_post_session_recap_opens_losses_in_a_modal(self):
        from datetime import timedelta

        ans = self.answer(self.user, self.roi(self.t_affinis), dict(AFFINIS, species=""))
        self.points(ans)
        self.client.force_login(self.user)
        since = int((ans.answered_at - timedelta(minutes=1)).timestamp() * 1000)
        res = self.client.post(
            reverse("game_exit"),
            {"round": str(ans.round_id), "since": since},
            content_type="application/json",
        )
        self.assertEqual(res.status_code, 200)
        losses = res.json()["recap"]["losses"]
        self.assertEqual(losses["answers"], 1)
        self.assertGreater(losses["lost"], 0)
        self.assertEqual(losses["ranks"][0]["rank"], "species")

        play_html = self.client.get(reverse("game_play", args=["mixed"])).content.decode()
        self.assertIn('id="recap-learn"', play_html)
        self.assertIn('class="hidden btn-secondary gem-learn-btn"', play_html)
        self.assertIn('aria-controls="recap-losses-dialog"', play_html)
        self.assertIn('id="recap-losses-dialog"', play_html)
        self.assertEqual(play_html.count('<dialog id="losses-info-dialog"'), 1)
        self.assertNotIn('href="/game/report/" class="inline-flex items-center justify-center gap-2 px-6 py-3.5', play_html)

    def test_home_last_session_recap_opens_losses_in_a_modal(self):
        from datetime import timedelta

        ans = self.answer(self.user, self.roi(self.t_affinis), dict(AFFINIS, species=""))
        self.points(ans)
        self.client.force_login(self.user)
        since = int((ans.answered_at - timedelta(minutes=1)).timestamp() * 1000)
        self.assertEqual(
            self.client.post(reverse("game_exit"), {"beacon": "1", "round": str(ans.round_id), "since": str(since)}).status_code,
            204,
        )
        home_html = self.client.get(reverse("game_home")).content.decode()
        self.assertIn('data-testid="last-session-losses-btn"', home_html)
        self.assertIn('id="last-session-losses-dialog"', home_html)
        self.assertIn('data-testid="losses-by-mode"', home_html)
        self.assertIn('data-testid="loss-mode-classify"', home_html)
        self.assertNotIn('data-testid="loss-bar-classify"', home_html)
        self.assertIn('data-testid="losses-info-btn"', home_html)
        self.assertEqual(home_html.count('<dialog id="losses-info-dialog"'), 1)
        self.assertIn("checked beetle", home_html)
        self.assertIn("this session", home_html)

    def test_losses_include_supports_custom_info_id_and_borderless_button(self):
        from django.template.loader import render_to_string

        losses = {
            "answers": 2,
            "lost": 12,
            "wrong": 1,
            "by_mode": [
                {
                    "key": "classify",
                    "name": "Naming",
                    "icon": "fi-rr-search-alt",
                    "lost": 8,
                    "share_pct": 67,
                    "bar_width_pct": 100,
                    "is_top": True,
                },
                {
                    "key": "pair",
                    "name": "Similarity",
                    "icon": "fi-rr-copy-alt",
                    "lost": 4,
                    "share_pct": 33,
                    "bar_width_pct": 50,
                    "is_top": False,
                },
            ],
        }
        html_with_dialog = render_to_string(
            "beetles/includes/game_losses.html",
            {"losses": losses, "info_id": "custom-losses-info"},
        )
        self.assertIn('data-info-dialog-open="custom-losses-info"', html_with_dialog)
        self.assertIn('aria-controls="custom-losses-info"', html_with_dialog)
        self.assertIn('id="custom-losses-info"', html_with_dialog)
        self.assertIn("bg-transparent", html_with_dialog)
        self.assertIn('bg-red-700" data-testid="loss-bar-classify"', html_with_dialog)
        self.assertIn('bg-red-500" data-testid="loss-bar-pair"', html_with_dialog)
        # Borderless (i) button must never use btn-secondary or border classes
        btn_start = html_with_dialog.rindex("<button", 0, html_with_dialog.index('data-testid="losses-info-btn"'))
        btn_tag = html_with_dialog[btn_start:html_with_dialog.index(">", btn_start) + 1]
        self.assertNotIn("btn-secondary", btn_tag)
        self.assertNotIn("border", btn_tag)
        self.assertNotIn("text-gray-400", btn_tag)

        html_without_dialog = render_to_string(
            "beetles/includes/game_losses.html",
            {"losses": losses, "info_id": "custom-losses-info", "include_info_dialog": False},
        )
        self.assertIn('data-info-dialog-open="custom-losses-info"', html_without_dialog)
        self.assertNotIn("<dialog", html_without_dialog)
