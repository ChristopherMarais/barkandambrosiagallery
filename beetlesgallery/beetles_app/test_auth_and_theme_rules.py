"""
Guards for the streamlined authentication flow and site theme rules (docs/design_theme.md):
  1. Zero back buttons (back_link.html, &larr;, ←) anywhere in accounts/ templates.
  2. Consistent centered white-card layout (max-w-lg, bg-white rounded-xl border border-gray-200)
     across Sign in, Sign up, Forgot password, Check your email, Email confirmed, and Set password.
  3. Sliding Sign in / Sign up segmented tabs (accounts/includes/auth_tabs.html) on logged-out auth
     pages, hidden when signed in.
  4. Authoritative theme rules documented in docs/design_theme.md and referenced in CLAUDE.md.
  5. No prose em-dashes or spaced en-dashes in user-facing template or JS copy.
"""
from html.parser import HTMLParser
from pathlib import Path
import re

from django.conf import settings
from django.test import SimpleTestCase
from django.urls import reverse

from beetlesgallery.beetles_app.testing import PageBehaviourCase

REPO_ROOT = Path(settings.BASE_DIR)
ALL_TEMPLATES = REPO_ROOT / "beetlesgallery" / "templates"
STATIC_JS = REPO_ROOT / "beetlesgallery" / "static" / "js"
ACCOUNTS_TEMPLATES = ALL_TEMPLATES / "accounts"
THEME_DOC = REPO_ROOT / "docs" / "design_theme.md"
CLAUDE_MD = REPO_ROOT / "CLAUDE.md"

_TEMPLATE_COMMENTS_RE = re.compile(
    r"<!--.*?-->|\{#.*?#\}|\{%\s*comment\s*%\}.*?\{%\s*endcomment\s*%\}|/\*.*?\*/",
    re.DOTALL,
)
_JS_LINE_COMMENT_RE = re.compile(r"(^|[ \t])//[^\n]*", re.MULTILINE)
_EMPTY_VALUE_PLACEHOLDERS_RE = re.compile(
    r"""default:\s*["'](?:\u2014|&mdash;)["']"""
    r"""|>\s*(?:\u2014|&mdash;)\s*<"""
    r"""|\{%\s*else\s*%\}\s*(?:\u2014|&mdash;)\s*\{%\s*endif\s*%\}"""
    r"""|(?:[?:]|\|\||,)\s*["'](?:\u2014|\\u2014|&mdash;)["']"""
    r"""|ID #\u2014"""
)
_PROSE_DASH_RE = re.compile(
    r"(?:\u2014|&mdash;|\\u2014|&#8212;|&#x2014;)"
    r"|[ \t](?:\u2013|&ndash;|&#8211;|&#x2013;)[ \t]",
    re.IGNORECASE,
)


def _find_prose_dash_lines(template_text):
    """Return (line_number, line) pairs containing prose em-dashes or spaced en-dashes."""
    # Preserve line numbers when removing multiline comments.
    cleaned = _TEMPLATE_COMMENTS_RE.sub(lambda m: "\n" * m.group(0).count("\n"), template_text)
    cleaned = _JS_LINE_COMMENT_RE.sub(r"\1", cleaned)
    hits = []
    for lineno, raw_line in enumerate(cleaned.splitlines(), 1):
        stripped = raw_line.strip()
        if stripped in ("\u2014", "&mdash;"):
            continue
        without_placeholders = _EMPTY_VALUE_PLACEHOLDERS_RE.sub("", raw_line)
        if _PROSE_DASH_RE.search(without_placeholders):
            hits.append((lineno, stripped))
    return hits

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
            "No em-dashes in UI copy",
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

    def test_no_prose_em_dashes_or_spaced_en_dashes_in_templates(self):
        # Sanity-check the detector itself so it cannot silently turn into a no-op.
        self.assertTrue(_find_prose_dash_lines("<p>No timer &mdash; take your time.</p>"))
        self.assertTrue(_find_prose_dash_lines("<dd>confidence&mdash;brighter borders</dd>"))
        self.assertTrue(_find_prose_dash_lines('<button title="Flagged — click to view"></button>'))
        self.assertTrue(_find_prose_dash_lines("<p>1 Jan &ndash; 7 Jan 2026</p>"))
        self.assertEqual(
            _find_prose_dash_lines(
                '<td>{{ val|default:"—" }}</td><span>&mdash;</span>'
                '<script>const x = a || "—"; // ok — comment\n</script>'
                "<p>Range: 2\u20132.5 mm (0&ndash;1)</p>"
            ),
            [],
        )

        offenders = []
        for path in sorted(ALL_TEMPLATES.rglob("*.html")):
            rel = path.relative_to(ALL_TEMPLATES).as_posix()
            text = path.read_text(encoding="utf-8")
            for lineno, line in _find_prose_dash_lines(text):
                offenders.append(f"{rel}:{lineno}: {line[:120]}")
        self.assertEqual(offenders, [], "Prose em-dashes or spaced en-dashes found in templates:\n" + "\n".join(offenders))

    def test_no_prose_em_dashes_or_spaced_en_dashes_in_static_js(self):
        offenders = []
        for path in sorted(STATIC_JS.rglob("*.js")):
            if path.name.endswith(".min.js"):
                continue
            rel = path.relative_to(STATIC_JS).as_posix()
            text = path.read_text(encoding="utf-8")
            for lineno, line in _find_prose_dash_lines(text):
                offenders.append(f"{rel}:{lineno}: {line[:120]}")
        self.assertEqual(offenders, [], "Prose em-dashes or spaced en-dashes found in static/js:\n" + "\n".join(offenders))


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


class UniqueEmailPerUserTests(PageBehaviourCase):
    def test_signup_rejects_duplicate_email_for_active_and_inactive_users(self):
        from django.contrib.auth import get_user_model
        from beetlesgallery.beetles_app.test_access import form_data

        User = get_user_model()
        User.objects.create_user("active-u", email="active@example.org", password="pw", is_active=True)
        User.objects.create_user("closed-u", email="closed@example.org", password="pw", is_active=False)

        for uname, email in (("dup1", "ACTIVE@example.org"), ("dup2", "CLOSED@example.org")):
            with self.subTest(email=email):
                resp = self.client.post(reverse("signup"), form_data(username=uname, email=email))
                self.assertEqual(resp.status_code, 200)
                self.assertContains(resp, "already exists")
                self.assertFalse(User.objects.filter(username=uname).exists())

    def test_create_account_and_my_account_enforce_unique_email(self):
        from django.contrib.auth import get_user_model

        User = get_user_model()
        existing = User.objects.create_user("existing-u", email="taken@example.org", password="pw")
        other = User.objects.create_user("other-u", email="other@example.org", password="pw")
        self.client.force_login(self.superuser)

        # Create account rejects duplicate email case-insensitively
        resp_dup = self.client.post(
            reverse("create_account"),
            {
                "username": "new-dup",
                "email": "TAKEN@example.org",
                "password1": "Strong-Pass-987!",
                "password2": "Strong-Pass-987!",
            },
        )
        self.assertEqual(resp_dup.status_code, 200)
        self.assertContains(resp_dup, "already exists")
        self.assertFalse(User.objects.filter(username="new-dup").exists())

        # Create account accepts unique email and normalizes to lowercase
        resp_ok = self.client.post(
            reverse("create_account"),
            {
                "username": "new-ok",
                "email": "Fresh@Example.ORG",
                "password1": "Strong-Pass-987!",
                "password2": "Strong-Pass-987!",
            },
        )
        self.assertEqual(resp_ok.status_code, 302)
        self.assertEqual(User.objects.get(username="new-ok").email, "fresh@example.org")

        # Edit user rejects assigning another user's email
        self.client.post(
            reverse("my_account"),
            {
                "action_edit_user": "1",
                "user_id": str(other.pk),
                "username": other.username,
                "email": existing.email.upper(),
                "role": "standard",
                "is_active": "on",
            },
        )
        other.refresh_from_db()
        self.assertEqual(other.email, "other@example.org")

    def test_django_admin_user_forms_enforce_unique_email(self):
        from django.contrib import admin
        from django.contrib.auth import get_user_model
        from beetlesgallery.beetles_app.forms import UniqueEmailUserChangeForm

        User = get_user_model()
        u1 = User.objects.create_user("adm1", email="one@example.org", password="pw")
        u2 = User.objects.create_user("adm2", email="two@example.org", password="pw")

        self.assertIs(admin.site._registry[User].form, UniqueEmailUserChangeForm)

        # Cannot change u2's email to u1's email (case-insensitive)
        bad_form = UniqueEmailUserChangeForm(
            data={"username": u2.username, "email": "ONE@example.org", "date_joined": u2.date_joined},
            instance=u2,
        )
        self.assertFalse(bad_form.is_valid())
        self.assertIn("email", bad_form.errors)

        # Keeping u1's own email is allowed
        ok_form = UniqueEmailUserChangeForm(
            data={"username": u1.username, "email": "ONE@example.org", "date_joined": u1.date_joined},
            instance=u1,
        )
        ok_form.is_valid()
        self.assertNotIn("email", ok_form.errors)


