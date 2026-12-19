"""The walkthrough lives in How it works (/game/how/) and starts on the play page."""
from django.urls import reverse

from beetlesgallery.beetles_app.test_game import GameCase


class HomeWalkthroughTests(GameCase):
    def test_how_it_works_links_to_the_walkthrough_and_it_starts_on_the_play_page(self):
        self.client.force_login(self.user)
        home = self.client.get(reverse("game_home")).content.decode()
        how = self.client.get(reverse("game_how")).content.decode()
        tour = f'{reverse("game_play", args=["mixed"])}?tour=1'
        modal_start = home.index('id="game-info-dialog"')
        modal_end = home.index("</dialog>", modal_start) + len("</dialog>")
        modal = home[modal_start:modal_end]
        home_outside_modal = home[:modal_start] + home[modal_end:]
        self.assertNotIn(f'href="{tour}"', home_outside_modal)
        self.assertIn(f'href="{tour}"', modal)
        self.assertIn(f'href="{tour}"', how)
        self.assertIn('data-first="1"', self.client.get(tour).content.decode())
