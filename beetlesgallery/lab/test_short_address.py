"""
The short address in the code on a label: /V/12345 (labels.py).

It is PRINTED on labels, and those lie in vials for decades. So it must never go away, never say more than it does, and never lead anywhere else than to
the page of that vial. When that page gets another address one day, this one has to lead there. The addresses stand here the way they are
printed, and not as reverse(...): when a test of this file fails, correct the code and not the test.
"""
from django.conf import settings
from django.db import connection
from django.test.utils import CaptureQueriesContext

from beetlesgallery.beetles_app.areas import SAMPLES_BROWSE, SAMPLES_EDIT
from beetlesgallery.beetles_app.testing import PageBehaviourCase

from .labels import address_on_label
from .testing import make_sample, person


class ShortAddressTests(PageBehaviourCase):
    def test_it_leads_to_the_page_of_the_vial(self):
        """A label has the first one. A phone or a person can write it in another way."""
        for address in ("/V/12345", "/V/12345/", "/v/12345", "/v/12345/"):
            answer = self.client.get(address)
            self.assertEqual((answer.status_code, answer["Location"]), (302, "/samples/vial/12345/"), address)   # 302: no browser keeps where it led to

    def test_what_is_printed(self):
        """The public address of the site, also on staging: nobody prints a label again because it was printed there."""
        self.assertEqual(settings.LIVE_URL, "https://barkandambrosiagallery.org")
        for is_staging, its_own, printed in ((False, "https://example.org", "HTTPS://EXAMPLE.ORG/V/12345"), (False, "https://example.org/", "HTTPS://EXAMPLE.ORG/V/12345"),
                                             (True, "https://staging.example.org", "HTTPS://BARKANDAMBROSIAGALLERY.ORG/V/12345")):
            with self.subTest(staging=is_staging), self.settings(STAGING=is_staging, SITE_URL=its_own):
                self.assertEqual(address_on_label(12345), printed)

    def test_the_same_for_every_number_and_everybody(self):
        """It looks nothing up, so it cannot tell anybody which vials there are."""
        make_sample(12)
        make_sample(13, public=False)
        answers = set()
        for user in (None, self.user, person("reader", SAMPLES_BROWSE), person("editor", SAMPLES_EDIT), self.superuser):
            self.client.logout()
            if user:
                self.client.force_login(user)
            for number in (12, 13, 99):
                with CaptureQueriesContext(connection) as asked:
                    answer = self.client.get(f"/V/{number}")
                self.assertFalse([query["sql"] for query in asked if '"lab_' in query["sql"]], (user, number))
                answers.add((answer.status_code, answer.content, answer["Location"].replace(str(number), "N")))
        self.assertEqual(answers, {(302, b"", "/samples/vial/N/")})

    def test_who_is_not_signed_in_gets_there_after_signing_in(self):
        make_sample(12, country="Freedonia")
        make_sample(13, public=False)
        person("reader", SAMPLES_BROWSE)
        for number, status in ((12, 200), (13, 404)):   # the page of the vial says what this person may see
            self.client.logout()
            sign_in = self.client.get(f"/V/{number}", follow=True)
            self.assertEqual(sign_in.redirect_chain[-1], (f"/accounts/login/?next=/samples/vial/{number}/", 302))
            self.assertContains(sign_in, f'name="next" value="/samples/vial/{number}/"')
            page = self.client.post("/accounts/login/", {"username": "reader", "password": "pw", "next": f"/samples/vial/{number}/"}, follow=True)
            self.assertEqual((page.request["PATH_INFO"], page.status_code), (f"/samples/vial/{number}/", status))

    def test_what_is_no_number(self):
        for address in ("/V", "/V/", "/V/abc", "/V/12a", "/V/-1", "/V/1.5", "/V/1/2", "/V/12345678901", "/V/%D9%A1%D9%A2"):   # the last one: 12 in Arabic digits
            self.assertEqual(self.client.get(address).status_code, 404, address)
        self.assertEqual(self.client.post("/V/12").status_code, 405)
