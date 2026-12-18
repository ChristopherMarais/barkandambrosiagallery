import zoneinfo

from django.contrib.auth import get_user_model
from django.db import connection
from django.http import HttpResponse
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from beetlesgallery.beetles_app.middleware import (
    TIMEZONE_COOKIE,
    UserTimezoneMiddleware,
    resolve_timezone,
)
from beetlesgallery.beetles_app.test_pages import PLAIN_STATIC


class UserTimezoneMiddlewareTests(SimpleTestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.seen = None

        def view(request):
            self.seen = timezone.get_current_timezone_name()
            return HttpResponse()

        self.middleware = UserTimezoneMiddleware(view)

    def tearDown(self):
        timezone.deactivate()

    def run_with_cookie(self, value=None):
        request = self.factory.get("/")
        if value is not None:
            request.COOKIES[TIMEZONE_COOKIE] = value
        self.middleware(request)
        return self.seen

    def test_no_cookie_uses_default(self):
        self.assertEqual(self.run_with_cookie(), "UTC")

    def test_valid_cookie_activates_timezone(self):
        self.assertEqual(self.run_with_cookie("America/New_York"), "America/New_York")

    def test_legacy_iana_aliases_canonicalize(self):
        cases = {
            "America/Buenos_Aires": "America/Argentina/Buenos_Aires",
            "Asia/Calcutta": "Asia/Kolkata",
            "Asia/Saigon": "Asia/Ho_Chi_Minh",
            "Europe/Kiev": "Europe/Kyiv",
            "Asia/Katmandu": "Asia/Kathmandu",
            "US/Eastern": "America/New_York",
            "UTC": "UTC",
        }
        for legacy, canonical in cases.items():
            with self.subTest(legacy=legacy):
                self.assertEqual(self.run_with_cookie(legacy), canonical)

    def test_unknown_timezone_falls_back_to_default(self):
        self.assertEqual(self.run_with_cookie("Not/AZone"), "UTC")

    def test_disallowed_and_pseudo_timezones_fall_back_to_default(self):
        self.assertEqual(self.run_with_cookie("Factory"), "UTC")
        self.assertEqual(self.run_with_cookie("build/etc/localtime"), "UTC")

    def test_malformed_value_falls_back_to_default(self):
        self.assertEqual(self.run_with_cookie("../../etc/passwd"), "UTC")

    def test_timezone_does_not_leak_into_next_request(self):
        self.run_with_cookie("Asia/Tokyo")
        self.assertEqual(self.run_with_cookie(), "UTC")


@override_settings(STORAGES=PLAIN_STATIC)
class PostgresTimezoneCompatibilityTests(TestCase):
    def tearDown(self):
        timezone.deactivate()
        super().tearDown()

    def test_every_resolved_timezone_is_accepted_by_postgres(self):
        """
        Every timezone name accepted by resolve_timezone() must exist in
        PostgreSQL's pg_timezone_names so TruncDate / TruncMonth / AT TIME ZONE
        never crash with DataError on any user's browser cookie.
        """
        if connection.vendor != "postgresql":
            self.skipTest("PostgreSQL-only compatibility check")

        with connection.cursor() as cursor:
            cursor.execute("SELECT name FROM pg_timezone_names")
            pg_names = {row[0] for row in cursor.fetchall()}

        unsupported = []
        resolved_keys = set()
        for raw in sorted(zoneinfo.available_timezones()):
            tz = resolve_timezone(raw)
            if tz is None:
                continue
            resolved_keys.add(tz.key)
            if tz.key not in pg_names:
                unsupported.append((raw, tz.key))

        self.assertEqual(
            unsupported,
            [],
            f"Resolved timezones missing from PostgreSQL pg_timezone_names: {unsupported[:10]}",
        )
        # Sanity check: common canonical zones are preserved and recognized.
        self.assertIn("America/Argentina/Buenos_Aires", resolved_keys)
        self.assertIn("Asia/Kolkata", resolved_keys)
        self.assertIn("Europe/Kyiv", resolved_keys)

    def test_game_home_succeeds_with_legacy_browser_timezone_cookies(self):
        user = get_user_model().objects.create_user(username="tz_player", password="pw")
        self.client.force_login(user)

        for tz_cookie in (
            "America/Buenos_Aires",
            "Asia/Calcutta",
            "Asia/Saigon",
            "Europe/Kiev",
            "US/Eastern",
            "Factory",
            "Not/Real",
        ):
            with self.subTest(tz_cookie=tz_cookie):
                self.client.cookies[TIMEZONE_COOKIE] = tz_cookie
                resp = self.client.get(reverse("game_home"))
                self.assertEqual(resp.status_code, 200)
