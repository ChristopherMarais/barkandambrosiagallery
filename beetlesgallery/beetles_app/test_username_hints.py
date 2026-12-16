"""
A player name rather than an email as the username, nudged by convenience, never by a rule (owner, 2026-12-03).

* Sign-in takes the username or the email, so nobody needs their email as a username to remember it.
* Sign up suggests a username from "Your name" (with a button for another), says the username is shown to other
  players with a live preview, and asks browsers for a nickname there, not the email.
* Nothing forbids an email as a username, and nothing tells people not to use one.
"""
from django.contrib.auth import get_user_model
from django.urls import reverse

from beetlesgallery.beetles_app.test_access import STRONG, AccessCase


class SignInWithEmailTests(AccessCase):
    def setUp(self):
        super().setUp()
        self.ada = get_user_model().objects.create_user("ada", "ada@example.org", STRONG)

    def login(self, username, password=STRONG):
        return self.client.post(reverse("login"), {"username": username, "password": password})

    def signed_in_as(self):
        return self.client.session.get("_auth_user_id")

    def test_the_email_signs_in_as_well_as_the_username(self):
        for name in ("ada", "ada@example.org", " Ada@Example.org "):
            with self.subTest(name=name):
                self.client.logout()
                self.assertEqual(self.login(name).status_code, 302)
                self.assertEqual(self.signed_in_as(), str(self.ada.pk))

    def test_a_wrong_password_still_fails(self):
        self.assertEqual(self.login("ada@example.org", "wrong-password").status_code, 200)
        self.assertIsNone(self.signed_in_as())

    def test_an_email_two_accounts_share_signs_in_to_the_one_whose_password_it_is(self):
        other = get_user_model().objects.create_user("ada2", "ada@example.org", "Another-Horse-7-Battery")
        self.login("ada@example.org", "Another-Horse-7-Battery")
        self.assertEqual(self.signed_in_as(), str(other.pk))

    def test_a_username_with_an_at_sign_still_signs_in(self):
        old = get_user_model().objects.create_user("bob@example.org", "bob@elsewhere.org", STRONG)
        self.login("bob@example.org")
        self.assertEqual(self.signed_in_as(), str(old.pk))

    def test_a_closed_account_cannot_sign_in_by_email(self):
        self.ada.is_active = False
        self.ada.save()
        self.login("ada@example.org")
        self.assertIsNone(self.signed_in_as())

    def test_an_unconfirmed_sign_up_is_told_why_when_signing_in_by_email(self):
        self.send(username="lovelace", email="lovelace@example.org")
        self.assertContains(self.login("lovelace@example.org"), "confirm your email first")

    def test_a_closed_account_blocks_a_second_signup_with_the_same_email(self):
        get_user_model().objects.create_user("old", "lovelace@example.org", "Old-Horse-1-Staple", is_active=False)
        res = self.send(username="lovelace", email="lovelace@example.org")
        self.assertContains(res, "already exists")
        self.assertFalse(get_user_model().objects.filter(username="lovelace").exists())

    def test_people_signed_in_before_this_stay_signed_in(self):
        self.client.force_login(self.ada, backend="django.contrib.auth.backends.ModelBackend")
        self.assertTrue(self.client.get(reverse("signup")).wsgi_request.user.is_authenticated)

    def test_the_sign_in_page_asks_for_either(self):
        page = self.client.get(reverse("login"))
        self.assertContains(page, ">Username or email</label>")
        self.assertContains(page, 'placeholder="Enter your username or email"')


class SignUpUsernameTests(AccessCase):
    def page(self):
        return self.client.get(reverse("signup")).content.decode()

    def test_the_username_is_a_player_name_shown_to_others(self):
        page = self.page()
        self.assertIn('Username <span class="font-normal text-gray-500">(shown to other players)</span>', page)
        self.assertIn('data-testid="username-preview"', page)
        self.assertIn("On the leaderboard:", page)

    def test_browsers_are_asked_for_a_nickname_not_the_email(self):
        page = self.page()
        box = page[page.index('id="id_username"'):]
        box = box[:box.index(">")]
        self.assertIn('autocomplete="nickname"', box)

    def test_a_username_is_suggested_from_the_name_with_a_button_for_another(self):
        page = self.page()
        self.assertIn('data-testid="username-another"', page)
        self.assertIn("function usernameIdeas(name)", page)
        self.assertIn("nameBox.addEventListener('input'", page)

    def test_no_rule_and_no_warning_about_emails(self):
        page = self.page().lower()
        for words in ("don't use your email", "do not use your email", "not your email", "instead of your email"):
            self.assertNotIn(words, page)
        response = self.send(username="ada@example.org")   # still allowed
        self.assertTrue(get_user_model().objects.filter(username="ada@example.org").exists(), response)

    def test_signed_in_the_page_has_no_username_box(self):
        self.client.force_login(self.superuser)
        page = self.page()
        self.assertNotIn('id="id_username"', page)
        self.assertNotIn("hidden>On the leaderboard:", page)
