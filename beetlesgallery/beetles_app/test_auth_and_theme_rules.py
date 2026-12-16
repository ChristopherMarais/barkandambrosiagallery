"""
Guards for the streamlined authentication flow and site theme rules (docs/design_theme.md):
  1. Zero back buttons (back_link.html, &larr;, ←) anywhere in accounts/ templates.
  2. Consistent centered white-card layout (max-w-lg, bg-white rounded-xl border border-gray-200)
     across Sign in, Sign up, Forgot password, Check your email, Email confirmed, and Set password.
  3. Sliding Sign in / Sign up segmented tabs (accounts/includes/auth_tabs.html) on logged-out auth
     pages, hidden when signed in.
  4. Authoritative theme rules documented in docs/design_theme.md and referenced in CLAUDE.md.
"""
from html.parser import HTMLParser
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase
from django.urls import reverse

from beetlesgallery.beetles_app.testing import PageBehaviourCase

REPO_ROOT = Path(settings.BASE_DIR)
ACCOUNTS_TEMPLATES = REPO_ROOT / "beetlesgallery" / "templates" / "accounts"
THEME_DOC = REPO_ROOT / "docs" / "design_theme.md"
CLAUDE_MD = REPO_ROOT / "CLAUDE.md"

AUTH_FLOW_TEMPLATES = (
    "signin.html",
    "request_access.html",
    "request_access_sent.html",
    "email_confirmed.html",
    "password_reset_form.html",
    "password_reset_done.html",
    "password_set.html",
)


class _LinkCollector(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []
        self._in_a = False
        self._attrs = {}
        self._text = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self._in_a = True
            self._attrs = dict(attrs)
            self._text = []

    def handle_data(self, data):
        if self._in_a:
            self._text.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self._in_a:
            self.links.append((self._attrs, " ".join("".join(self._text).split())))
            self._in_a = False
            self._attrs = {}
            self._text = []


class AuthThemeStaticRulesTests(SimpleTestCase):
    def test_zero_back_links_in_any_accounts_template(self):
        for path in sorted(ACCOUNTS_TEMPLATES.rglob("*.html")):
            rel = path.relative_to(ACCOUNTS_TEMPLATES).as_posix()
            text = path.read_text(encoding="utf-8")
            with self.subTest(template=rel):
                self.assertNotIn("back_link.html", text)
                self.assertNotIn("&larr;", text)
                self.assertNotIn("\u2190", text)
                self.assertNotIn("Back to the gallery", text)

    def test_auth_flow_uses_consistent_centered_white_cards_and_no_grey_form_boxes(self):
        for rel in AUTH_FLOW_TEMPLATES:
            text = (ACCOUNTS_TEMPLATES / rel).read_text(encoding="utf-8")
            with self.subTest(template=rel):
                self.assertIn("max-w-lg", text)
                self.assertIn("rounded-xl border border-gray-200 bg-white shadow-xs", text)
                self.assertNotIn("bg-gray-50 rounded-xl", text)
                self.assertNotIn("bg-black", text)

    def test_theme_rules_doc_exists_and_is_linked_from_claude_md(self):
        self.assertTrue(THEME_DOC.is_file(), "docs/design_theme.md must exist")
        doc = THEME_DOC.read_text(encoding="utf-8")
        for required_phrase in (
            "No back buttons by default",
            ".btn-main",
            ".btn-primary",
            ".btn-secondary",
            ".loading-spinner",
            ".tab-segmented-group",
            "accent-color: var(--color-gray-600)",
            "What do the columns mean?",
        ):
            self.assertIn(required_phrase, doc)

        claude = CLAUDE_MD.read_text(encoding="utf-8")
        self.assertIn("docs/design_theme.md", claude)


class StreamlinedAuthFlowViewTests(PageBehaviourCase):
    def _links(self, html):
        parser = _LinkCollector()
        parser.feed(html)
        return parser.links

    def test_logged_out_auth_pages_render_sliding_tabs_and_zero_back_arrows(self):
        cases = [
            (reverse("login"), "auth-tab-signin"),
            (reverse("signup"), "request-access"),
            (reverse("password_reset"), None),
            (reverse("password_reset_done"), None),
        ]
        for url, active_testid in cases:
            with self.subTest(url=url):
                resp = self.client.get(url)
                self.assertEqual(resp.status_code, 200)
                html = resp.content.decode("utf-8")
                self.assertIn('data-testid="auth-tabs"', html)
                self.assertIn("tab-segmented-group", html)
                self.assertNotIn("\u2190", html)
                self.assertNotIn("&larr;", html)
                links = self._links(html)
                if active_testid:
                    matching = [attrs for attrs, _ in links if attrs.get("data-testid") == active_testid]
                    self.assertEqual(len(matching), 1)
                    self.assertIn("tab-segment-active", matching[0].get("class", ""))
                    self.assertEqual(matching[0].get("aria-current"), "page")

    def test_signin_has_password_toggle_and_inline_forgot_link(self):
        resp = self.client.get(reverse("login"))
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode("utf-8")
        self.assertIn('aria-label="Toggle password visibility"', html)
        self.assertIn(f'href="{reverse("password_reset")}"', html)
        self.assertIn("Forgot password?", html)

    def test_signed_in_request_access_hides_logged_out_auth_tabs(self):
        self.client.force_login(self.user)
        resp = self.client.get(reverse("request_access"))
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode("utf-8")
        self.assertNotIn('data-testid="auth-tabs"', html)
        self.assertNotIn('data-testid="basic-summary"', html)
        self.assertNotIn("&larr;", html)

    def test_request_access_sent_and_email_confirmed_have_clean_actions_without_back_links(self):
        sent = self.client.get(reverse("request_access_sent"))
        self.assertEqual(sent.status_code, 200)
        sent_html = sent.content.decode("utf-8")
        self.assertIn('data-testid="signup-done-signin"', sent_html)
        self.assertNotIn("Back to the gallery", sent_html)
        self.assertNotIn("&larr;", sent_html)

        expired = self.client.get(reverse("verify_email", args=["invalid", "token"]))
        self.assertEqual(expired.status_code, 200)
        expired_html = expired.content.decode("utf-8")
        self.assertIn("This link has expired", expired_html)
        self.assertIn('data-testid="email-expired-signup"', expired_html)
        self.assertNotIn("Back to the gallery", expired_html)
        self.assertNotIn("&larr;", expired_html)

