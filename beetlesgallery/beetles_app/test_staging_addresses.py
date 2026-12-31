"""No address of a real person is left on staging, not in an email field and not inside any other text, and no name (docs/staging.md)."""
from io import StringIO

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings

from beetlesgallery.beetles_app.management.commands.staging_prepare import make_up_names, scrub_emails
from beetlesgallery.beetles_app.models import AccessRequest
from beetlesgallery.beetles_app.testing import make_image


class AddressesInOtherTextsTests(TestCase):
    @override_settings(STAGING=True, STAGING_ACCOUNT="stagedtesting", STAGING_PASSWORD="made-up")
    def test_the_name_of_an_account_can_be_one(self):
        jane, al = (get_user_model().objects.create_user(name) for name in ("jane@example.org", "al"))
        call_command("staging_prepare", stdout=StringIO())
        jane.refresh_from_db()
        al.refresh_from_db()
        self.assertEqual((jane.username, al.username), (f"staging-{jane.pk}@staging.invalid", "al"))
        self.assertTrue(self.client.login(username="stagedtesting", password="made-up"))

    def test_an_email_field_as_a_whole(self):
        """Also when what somebody typed there is no real address."""
        asked = AccessRequest.objects.create(name="Bob", email="bob(at)example")
        self.assertEqual(scrub_emails(), 1)
        asked.refresh_from_db()
        self.assertEqual(asked.email, f"staging-{asked.pk}@staging.invalid")

    def test_in_the_middle_of_a_text(self):
        image = make_image(image_notes="Ask jane.doe+beetles@mail.example.co.uk or J_D@EXAMPLE.org. Taken 5 @ 10x, @home.")
        self.assertEqual(scrub_emails(), 2)   # and in its history
        image.refresh_from_db()
        its = f"staging-{image.pk}@staging.invalid"
        self.assertEqual(image.image_notes, f"Ask {its} or {its}. Taken 5 @ 10x, @home.")
        self.assertRegex(image.history.get().image_notes, r"^Ask staging-\S+@staging\.invalid or staging-\S+@staging\.invalid\. Taken")
        self.assertEqual(scrub_emails(), 0)   # as after every update of staging

    def test_a_short_field_gets_what_fits(self):
        account = get_user_model().objects.create_user("al")
        name = get_user_model()._meta.get_field("first_name")
        account.first_name = " ".join(["a@b.org"] * 18)   # 143 letters: with the longer ones it would be too long
        account.save()
        self.assertEqual(scrub_emails(), 1)
        account.refresh_from_db()
        self.assertEqual(len(account.first_name), name.max_length)
        self.assertNotIn("b.org", account.first_name)


class NamesTests(TestCase):
    @override_settings(STAGING=True, STAGING_ACCOUNT="stagedtesting", STAGING_PASSWORD="made-up")
    def test_the_names_of_accounts(self):
        jane = get_user_model().objects.create_user("jd", first_name="Jane", last_name="Doe")
        whole = get_user_model().objects.create_user("whole", first_name="Jane Doe")   # as an approved request makes it (access.py)
        get_user_model().objects.create_user("al")
        out = StringIO()
        call_command("staging_prepare", stdout=out)
        self.assertIn(" 3 names and texts of people made up", out.getvalue())
        names = {account.username: (account.first_name, account.last_name) for account in get_user_model().objects.all()}
        self.assertEqual(names, {"jd": (f"Person {jane.pk}", "Example"), "whole": (f"Person {whole.pk}", ""), "al": ("", ""), "stagedtesting": ("", "")})

    def test_the_names_in_requests_for_access_and_what_they_wrote(self):
        """In the reason somebody can say who they are, and in the note the approver can."""
        asked = AccessRequest.objects.create(name="Jane Doe", email="jane@example.org", affiliation="A museum", reason="I am Jane",
                                             decision_note="Jane is one of us")
        short = AccessRequest.objects.create(name="Al", email="al@example.org")
        self.assertEqual(make_up_names(), 4)
        asked.refresh_from_db()
        short.refresh_from_db()
        self.assertEqual((asked.name, asked.reason, asked.decision_note), (f"Person {str(asked.pk)[:8]}", "A made-up reason", "A made-up note"))
        self.assertEqual((asked.affiliation, short.name, short.reason, short.decision_note), ("A museum", f"Person {str(short.pk)[:8]}", "", ""))
        self.assertEqual(make_up_names(), 0)   # as after every update of staging
