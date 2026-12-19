"""
Usernames that are email addresses are shown to other players with the "@domain" removed ("jane" on the
leaderboard, the podium, last week's top players, profiles, expertise pages, and attribution badges, without "@…").
Staff pages keep the whole username, and the leaderboard search only matches what is shown, so a guessed address
finds nobody.
"""
from django.test import SimpleTestCase
from django.urls import reverse

from beetlesgallery.beetles_app import game_board
from beetlesgallery.beetles_app.models import PlayerScore
from beetlesgallery.beetles_app.player_names import shown_name
from beetlesgallery.beetles_app.test_game_scoring import ScoringCase

ADDRESS = "jane.smith@example.org"


class ShownNameTests(SimpleTestCase):
    def test_an_email_drops_the_at_sign_and_domain(self):
        self.assertEqual(shown_name(ADDRESS), "jane.smith")
        self.assertEqual(shown_name("J.Doe+bugs@mail.uni.edu"), "J.Doe+bugs")

    def test_other_usernames_are_left_as_they_are(self):
        for name in ("jsmith", "bark@fan", "@home", "@example.org", "", None):
            with self.subTest(name=name):
                self.assertEqual(shown_name(name), name)


class PagesTests(ScoringCase):
    def setUp(self):
        super().setUp()
        self.jane = self.player(ADDRESS)
        self.ann = self.player("ann")
        PlayerScore.objects.create(player=self.jane, score=500, rating=0.6, accuracy=0.6, judged=40, viewed=50)
        PlayerScore.objects.create(player=self.ann, score=200, rating=0.8, accuracy=0.9, judged=40, viewed=90)
        self.client.force_login(self.ann)

    def page(self, url):
        return self.client.get(url).content.decode()

    def assertShort(self, html):
        self.assertIn("jane.smith", html)
        self.assertNotIn("jane.smith@", html)
        self.assertNotIn("@…", html)
        self.assertNotIn("example.org", html)

    def test_the_leaderboard_shows_the_short_name(self):
        self.assertShort(self.page(reverse("game_leaderboard") + "?period=all"))

    def test_the_profile_and_expertise_pages_show_the_short_name(self):
        self.assertShort(self.page(reverse("game_profile", args=[self.jane.id])))
        self.assertShort(self.page(reverse("game_player_expertise", args=[self.jane.id])))

    def test_searching_a_guessed_address_finds_nobody(self):
        names = lambda q: [r["username"] for r in game_board.board(q=q, period="all")]   # noqa: E731
        self.assertEqual(names("example.org"), [])
        self.assertEqual(names(ADDRESS), [])
        self.assertEqual(names("@"), [])
        self.assertEqual(names("jane.smith"), [ADDRESS])

    def test_staff_still_see_the_whole_username(self):
        from django.contrib.auth import get_user_model
        self.client.force_login(get_user_model().objects.create_superuser("boss", password="pw"))
        self.assertIn(ADDRESS, self.page(reverse("game_player_report", args=[self.jane.id])))
