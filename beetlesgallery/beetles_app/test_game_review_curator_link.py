"""
History round reviews expose only the flag button (never an Open in annotator / edit button), even for curators
and superusers. Curators open flagged items in the annotator from the Settings review queue instead.
"""
from django.contrib.auth import get_user_model
from django.urls import reverse

from beetlesgallery.beetles_app import areas, game, game_feedback
from beetlesgallery.beetles_app.models import AreaGrant, GameAnswer, GameRound
from beetlesgallery.beetles_app.test_game import AFFINIS, GameCase


class CuratorLinkTests(GameCase):
    def played(self, player):
        """A finished round of one verified beetle, answered by ``player``."""
        beetle = self.roi(self.t_affinis)
        rnd = GameRound.objects.create(player=player, mode="classify", items=[{"a": str(beetle.id), "b": None, "check": True}])
        GameAnswer.objects.create(round=rnd, player=player, mode="classify", index=0, roi=beetle, is_check=True, **AFFINIS)
        game.finish_round(rnd)
        return rnd, beetle

    def page(self, player):
        rnd, _ = self.played(player)
        self.client.force_login(player)
        res = self.client.get(reverse("game_round_review", args=[rnd.id]))
        self.assertEqual(res.status_code, 200)
        return res.content.decode()

    def test_the_review_knows_each_beetles_photo(self):
        rnd, beetle = self.played(self.user)
        side = game_feedback.round_feedback(rnd)["items"][0]["sides"][0]
        self.assertEqual(side["image_id"], str(beetle.image_asset_id))

    def test_history_round_review_has_flag_button_only_and_no_edit_button(self):
        curator = get_user_model().objects.create_user("curator", password="pw")
        AreaGrant.objects.create(user=curator, area=areas.ANNOTATE)
        AreaGrant.objects.create(user=curator, area=areas.VALIDATE)
        for player in (self.user, curator, self.superuser):
            with self.subTest(user=player.username):
                page = self.page(player)
                self.assertIn('fi-rr-flag', page)
                self.assertNotIn('open-in-annotator', page)
                self.assertNotIn('fi-rr-edit', page)
                self.assertNotIn('Open in annotator', page)
                self.assertNotIn('const ANNOTATE_URL', page)
