"""
Tests for PR 1: unified loading spinner, spinning beetle tab favicon, mobile inline header tabs,
friendly CSRF redirect/JSON handler, single-device login enforcement, active session UI,
and site-wide minimalist theme/copy/title/alignment polish.
"""
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.messages import get_messages
from django.contrib.sessions.models import Session
from django.core.cache import cache
from django.http import HttpResponse
from django.test import Client, RequestFactory, override_settings
from django.urls import reverse

from beetlesgallery.beetles_app import auth_sessions
from beetlesgallery.beetles_app.models import UserActiveSession
from beetlesgallery.beetles_app.testing import PageBehaviourCase

ROOT = Path(settings.BASE_DIR) / "beetlesgallery"
TEMPLATES = ROOT / "templates"
User = get_user_model()


class FriendlyCsrfTests(PageBehaviourCase):
    def test_signed_out_html_csrf_failure_redirects_to_login_with_friendly_message(self):
        strict = Client(enforce_csrf_checks=True)
        res = strict.post(reverse("login"), {"username": "nobody", "password": "wrong"})
        self.assertEqual(res.status_code, 302)
        self.assertIn(reverse("login"), res["Location"])
        self.assertIn("csrf_retry=1", res["Location"])
        followed = strict.get(res["Location"])
        self.assertEqual(followed.status_code, 200)
        msgs = [str(m) for m in get_messages(followed.wsgi_request)]
        self.assertIn("Your session expired. Please sign in and try again.", msgs)

    def test_signed_in_html_csrf_failure_redirects_to_same_origin_referer_and_blocks_external(self):
        strict = Client(enforce_csrf_checks=True)
        strict.force_login(self.user)
        referer = f"http://testserver{reverse('my_account')}"
        res = strict.post(reverse("my_account"), {"action_change_password": "1"}, HTTP_REFERER=referer)
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res["Location"], f"{reverse('my_account')}?csrf_retry=1")
        followed = strict.get(res["Location"])
        msgs = [str(m) for m in get_messages(followed.wsgi_request)]
        self.assertIn("That page expired. Please try again.", msgs)

        # External referer must never be trusted
        ext = strict.post(reverse("my_account"), {"action_change_password": "1"}, HTTP_REFERER="https://evil.example/phish")
        self.assertEqual(ext.status_code, 302)
        self.assertEqual(ext["Location"], f"{reverse('my_account')}?csrf_retry=1")

    def test_csrf_retry_loop_guard_breaks_redirect_loops(self):
        strict = Client(enforce_csrf_checks=True)
        res_anon = strict.post(f"{reverse('login')}?csrf_retry=1", {"username": "x", "password": "y"})
        self.assertEqual(res_anon.status_code, 302)
        self.assertEqual(res_anon["Location"], reverse("login"))

        strict.force_login(self.user)
        res_auth = strict.post(f"{reverse('my_account')}?csrf_retry=1", {"action_change_password": "1"})
        self.assertEqual(res_auth.status_code, 302)
        self.assertEqual(res_auth["Location"], reverse("image_browser"))

    def test_ajax_and_json_csrf_failure_returns_403_json(self):
        strict = Client(enforce_csrf_checks=True)
        strict.force_login(self.user)
        xhr = strict.post(
            reverse("my_account"),
            {"action_change_password": "1"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(xhr.status_code, 403)
        self.assertEqual(xhr.json()["csrf_failed"], True)
        self.assertIn("session expired", xhr.json()["error"].lower())

        json_accept = strict.post(
            reverse("my_account"),
            {"action_change_password": "1"},
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(json_accept.status_code, 403)
        self.assertEqual(json_accept.json()["csrf_failed"], True)


class SingleDeviceSessionTests(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.alice = User.objects.create_user("alice_single", password="secret-password-1")

    def test_device_label_parser(self):
        self.assertEqual(
            auth_sessions.parse_device_label("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/125.0 Safari/537.36"),
            "Chrome on Windows",
        )
        self.assertEqual(
            auth_sessions.parse_device_label("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 Version/17.0 Mobile Safari/604.1"),
            "Safari on iPhone",
        )
        self.assertEqual(
            auth_sessions.parse_device_label("Mozilla/5.0 (Macintosh; Intel Mac OS X 10.15; rv:126.0) Gecko/20100101 Firefox/126.0"),
            "Firefox on macOS",
        )
        self.assertEqual(auth_sessions.parse_device_label(""), "Web browser")

    def test_second_device_login_invalidates_first_device_session(self):
        device_a = Client()
        device_b = Client()

        res_a = device_a.post(
            reverse("login"),
            {"username": "alice_single", "password": "secret-password-1"},
            HTTP_USER_AGENT="Mozilla/5.0 (Windows NT 10.0) Chrome/125.0 Safari/537.36",
        )
        self.assertEqual(res_a.status_code, 302)
        key_a = device_a.session.session_key
        active = UserActiveSession.objects.get(user=self.alice)
        self.assertEqual(active.session_key, key_a)
        self.assertEqual(active.device_label, "Chrome on Windows")
        self.assertTrue(Session.objects.filter(session_key=key_a).exists())

        # Device B signs in as the same user
        res_b = device_b.post(
            reverse("login"),
            {"username": "alice_single", "password": "secret-password-1"},
            HTTP_USER_AGENT="Mozilla/5.0 (iPhone; CPU iPhone OS 17_0) Version/17.0 Safari/604.1",
        )
        self.assertEqual(res_b.status_code, 302)
        key_b = device_b.session.session_key
        self.assertNotEqual(key_a, key_b)

        # Previous DB session is deleted immediately and UserActiveSession points to Device B
        self.assertFalse(Session.objects.filter(session_key=key_a).exists())
        active.refresh_from_db()
        self.assertEqual(active.session_key, key_b)
        self.assertEqual(active.device_label, "Safari on iPhone")

        # Device A's next HTML request gets redirected to login with a friendly explanation
        kicked = device_a.get(reverse("my_account"))
        self.assertRedirects(kicked, reverse("login"), fetch_redirect_response=False)
        login_page = device_a.get(reverse("login"))
        msgs = [str(m) for m in get_messages(login_page.wsgi_request)]
        self.assertIn(auth_sessions.DISPLACED_MESSAGE, msgs)

        # Device B remains cleanly signed in
        ok_b = device_b.get(reverse("my_account"))
        self.assertEqual(ok_b.status_code, 200)
        self.assertContains(ok_b, "Safari on iPhone")

    def test_mismatched_active_session_returns_401_for_ajax_and_logs_out_html(self):
        client = Client()
        client.force_login(self.alice)
        # Simulate another device taking over UserActiveSession while old DB session still exists
        UserActiveSession.objects.filter(user=self.alice).update(session_key="other-device-session-key")
        cache.delete(auth_sessions._active_cache_key(self.alice.pk))

        ajax_res = client.get(reverse("my_account"), HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertEqual(ajax_res.status_code, 401)
        self.assertEqual(ajax_res.json()["session_displaced"], True)

        # HTML request with a mismatched session also logs out and redirects to login
        client2 = Client()
        client2.force_login(self.alice)
        UserActiveSession.objects.filter(user=self.alice).update(session_key="newer-device-session-key")
        cache.delete(auth_sessions._active_cache_key(self.alice.pk))
        html_res = client2.get(reverse("my_account"))
        self.assertRedirects(html_res, reverse("login"), fetch_redirect_response=False)

    @override_settings(STAGING=True, STAGING_ACCOUNT="stagedtesting")
    def test_shared_staging_account_is_exempt_from_single_device_enforcement(self):
        shared = User.objects.create_user("stagedtesting", password="pw", is_superuser=True, is_staff=True)
        c1, c2 = Client(), Client()
        c1.force_login(shared)
        c2.force_login(shared)
        self.assertEqual(c1.get(reverse("my_account")).status_code, 200)
        self.assertEqual(c2.get(reverse("my_account")).status_code, 200)
        self.assertFalse(UserActiveSession.objects.filter(user=shared).exists())

    def test_stateless_request_without_session_key_is_untouched(self):
        factory = RequestFactory()
        req = factory.get("/api/v1/beetles/")
        req.user = self.alice
        req.session = mock.Mock(session_key=None)
        mw = auth_sessions.SingleDeviceSessionMiddleware(lambda r: HttpResponse("ok"))
        res = mw(req)
        self.assertEqual(res.status_code, 200)

    def test_profile_active_device_card_and_sign_out_other_devices_action(self):
        client = Client()
        client.force_login(self.alice)
        page = client.get(reverse("my_account"))
        self.assertContains(page, 'data-testid="active-session-card"')
        self.assertContains(page, 'data-testid="sign-out-devices-btn"')

        old_key = client.session.session_key
        res = client.post(reverse("sign_out_devices"))
        self.assertRedirects(res, reverse("my_account"), fetch_redirect_response=False)
        new_key = client.session.session_key
        self.assertNotEqual(old_key, new_key)
        self.assertEqual(UserActiveSession.objects.get(user=self.alice).session_key, new_key)
        self.assertEqual(client.get(reverse("my_account")).status_code, 200)


class ThemeSpinnerMobileTabsAndPolishTests(PageBehaviourCase):
    def test_unified_spinner_and_favicon_in_base_and_assets(self):
        base = (TEMPLATES / "base.html").read_text(encoding="utf-8")
        self.assertIn('id="site-favicon"', base)
        self.assertIn('class="nav-loading-box"', base)
        self.assertIn("loading-spinner nav-spinner", base)
        self.assertIn('<span class="nav-loading-text">Loading</span>', base)
        self.assertNotIn("Loading&hellip;", base)
        self.assertIn("overflow-x-clip", base)
        self.assertNotIn("overflow-x-hidden", base)
        self.assertIn("text-amber-700", base)
        self.assertNotIn("text-yellow-600/70", base)
        self.assertIn("p-4 rounded-lg border", base)

    def test_mobile_inline_tabs_hide_title_on_multi_tab_pages_and_keep_title_otherwise(self):
        # Single-tab / no-tab pages keep mobile-nav-title
        for url in (reverse("image_browser"), reverse("interactions_preview"), reverse("team")):
            html = self.client.get(url).content.decode()
            self.assertIn('data-testid="mobile-nav-title"', html)
            self.assertNotIn('data-testid="mobile-section-tabs"', html)

        # Multi-tab page renders inline mobile tabs and omits mobile-nav-title
        self.client.force_login(self.superuser)
        html = self.client.get(reverse("my_account")).content.decode()
        self.assertIn('data-testid="mobile-section-tabs"', html)
        self.assertIn('data-testid="mobile-page-tabs"', html)
        self.assertNotIn('data-testid="mobile-nav-title"', html)
        self.assertIn("section-tabs-bar hidden lg:block", html)

    def test_color_discipline_copy_titles_and_inline_tabs(self):
        classify = (TEMPLATES / "beetles" / "tool_classify.html").read_text(encoding="utf-8")
        self.assertIn("{% block title %}IBBI-AI", classify)
        self.assertNotIn("rgba(99, 102, 241", classify)
        self.assertNotIn("animate-ping", classify)
        self.assertIn("rgba(55, 65, 81, 0.75)", classify)
        self.assertIn("loading-spinner loading-spinner-sm", classify)

        interactions = (TEMPLATES / "beetles" / "interactions_preview.html").read_text(encoding="utf-8")
        self.assertNotIn("hover:text-blue-700", interactions)
        self.assertNotIn("text-emerald-600", interactions)
        self.assertNotIn("border-b-2 border-gray-900", interactions)
        self.assertIn('<span class="loading-spinner" aria-hidden="true"></span>', interactions)

        data_mgmt = (TEMPLATES / "beetles" / "data_management.html").read_text(encoding="utf-8")
        self.assertIn("Images &rarr; Uploads", data_mgmt)
        self.assertNotIn("Images &rarr; Data", data_mgmt)
        self.assertIn("{% if download_jobs %}", data_mgmt)

        tax = (TEMPLATES / "beetles" / "taxonomy_browser.html").read_text(encoding="utf-8")
        self.assertIn("{% block title %}Taxonomy browser", tax)
        self.assertIn("calc(100vh - 15.5rem)", tax)

        fact_changes = (TEMPLATES / "beetles" / "fact_changes.html").read_text(encoding="utf-8")
        self.assertIn("choose Edit facts", fact_changes)
        self.assertIn("tab-segmented-group", fact_changes)

        for rel in (
            "beetles/fact_upload.html",
            "beetles/interaction_review.html",
            "beetles/game_history.html",
            "beetles/game_leaderboard.html",
            "beetles/game_settings.html",
        ):
            src = (TEMPLATES / rel).read_text(encoding="utf-8")
            self.assertIn("tab-segmented-group", src, rel)

        for rel in (
            "beetles/game_how.html",
            "beetles/game_profile.html",
            "accounts/signup.html",
        ):
            src = (TEMPLATES / rel).read_text(encoding="utf-8")
            self.assertNotIn("back_link.html", src, rel)

        report = (TEMPLATES / "beetles" / "game_report.html").read_text(encoding="utf-8")
        self.assertIn("{% if not is_self %}", report)

        for rel in (
            "beetles/tool_classify.html",
            "beetles/game_home.html",
            "beetles/game_leaderboard.html",
            "beetles/game_unlocks.html",
            "beetles/game_expertise.html",
            "beetles/game_history.html",
            "beetles/game_settings.html",
            "beetles/fact_game.html",
            "beetles/taxon_page.html",
        ):
            src = (TEMPLATES / rel).read_text(encoding="utf-8")
            self.assertIn("{% block title %}", src, rel)
