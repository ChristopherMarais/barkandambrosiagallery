"""
Tests for desktop sidebar hover/keyboard flyout submenus and mobile drawer direct sub-tab links.

Verifies:
- `section_menu_tabs()` enforces `may_open()` (including explicit grants and explicit denies) and omits
  sections with fewer than 2 permitted tabs.
- Desktop `#sidenav` renders flyouts (`sidenav-flyout-<section>`) and menuitem links (`sidenav-tab-<section>-<tab>`)
  strictly matching each user's permitted tabs (anonymous, regular user, granted BOXES/BULK_VALIDATE,
  explicitly denied tab via `AreaGrant(allowed=False)`, and superuser), omitting Play and Account & settings
  which link straight to their home pages without sidebar submenus.
- Active tab inside a flyout carries `aria-current="page"` and `is-current`.
- Mobile drawer (`#mobile-menu`) renders expandable sub-tab links for sections with 2+ permitted tabs,
  defaulting expanded only for the active section.
- Static CSS/HTML structure keeps icons centered, escapes `#sidenav` overflow clipping via `position: fixed`,
  supports keyboard/hover interaction, and follows site theme rules.
"""
from html.parser import HTMLParser

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.test import SimpleTestCase
from django.urls import reverse

from beetlesgallery.beetles_app import site_sections
from beetlesgallery.beetles_app.areas import (
    BOXES, BULK_VALIDATE, MY_DATA, PREDICTIONS, UPLOAD,
)
from beetlesgallery.beetles_app.models import AreaGrant
from beetlesgallery.beetles_app.site_sections import BY_KEY, section_menu_tabs
from beetlesgallery.beetles_app.testing import PageBehaviourCase

User = get_user_model()
BASE_HTML = settings.BASE_DIR / "beetlesgallery" / "templates" / "base.html"


class _NavSubmenuParser(HTMLParser):
    """Parse desktop flyouts and mobile sub-tab containers without fragile regexes."""

    def __init__(self):
        super().__init__()
        self.flyouts = {}        # section_key -> {"attrs": dict, "links": [dict]}
        self.mobile_subnavs = {} # section_key -> {"attrs": dict, "links": [dict]}
        self.mobile_toggles = {} # section_key -> attrs dict
        self.scripts = []
        self._stack = []         # list of (tag, container_kind, section_key)
        self._current_link = None
        self._in_script = False
        self._script_chunks = []

    def handle_starttag(self, tag, attrs):
        attr_map = dict(attrs)
        testid = attr_map.get("data-testid", "")

        if tag == "script":
            self._in_script = True
            self._script_chunks = []

        if tag == "button" and testid.startswith("mobile-subnav-toggle-"):
            sec = testid[len("mobile-subnav-toggle-"):]
            self.mobile_toggles[sec] = attr_map

        kind = None
        sec = None
        if tag == "div" and testid.startswith("sidenav-flyout-"):
            kind = "flyout"
            sec = testid[len("sidenav-flyout-"):]
            self.flyouts[sec] = {"attrs": attr_map, "links": []}
        elif tag == "div" and testid.startswith("mobile-subnav-"):
            kind = "mobile"
            sec = testid[len("mobile-subnav-"):]
            self.mobile_subnavs[sec] = {"attrs": attr_map, "links": []}
        self._stack.append((tag, kind, sec))

        if tag == "a":
            active = next(((k, s) for _, k, s in reversed(self._stack) if k is not None), None)
            if active is not None:
                self._current_link = {
                    "container_kind": active[0],
                    "section": active[1],
                    "attrs": attr_map,
                    "text_parts": [],
                }

    def handle_data(self, data):
        if self._in_script:
            self._script_chunks.append(data)
        if self._current_link is not None:
            self._current_link["text_parts"].append(data)

    def handle_endtag(self, tag):
        if tag == "script" and self._in_script:
            self.scripts.append("".join(self._script_chunks))
            self._in_script = False
            self._script_chunks = []

        if tag == "a" and self._current_link is not None:
            link = self._current_link
            self._current_link = None
            entry = {
                "href": link["attrs"].get("href", ""),
                "testid": link["attrs"].get("data-testid", ""),
                "role": link["attrs"].get("role", ""),
                "aria_current": link["attrs"].get("aria-current"),
                "classes": link["attrs"].get("class", "").split(),
                "label": " ".join("".join(link["text_parts"]).split()),
            }
            if link["container_kind"] == "flyout":
                self.flyouts[link["section"]]["links"].append(entry)
            else:
                self.mobile_subnavs[link["section"]]["links"].append(entry)

        for idx in range(len(self._stack) - 1, -1, -1):
            if self._stack[idx][0] == tag:
                self._stack.pop(idx)
                break


def _parse_nav(html):
    parser = _NavSubmenuParser()
    parser.feed(html)
    return parser


class SectionMenuTabsHelperTests(PageBehaviourCase):
    def _fresh(self, user):
        return User.objects.get(pk=user.pk)

    def test_anonymous_user_gets_no_section_menu_tabs(self):
        anon = AnonymousUser()
        for section in site_sections.SECTIONS:
            with self.subTest(section=section.key):
                self.assertEqual(section_menu_tabs(section, anon, "/beetles/"), [])

    def test_regular_user_gets_tabs_only_for_multi_tab_sections(self):
        self.assertEqual(section_menu_tabs(BY_KEY["images"], self.user, "/beetles/"), [])
        self.assertEqual(section_menu_tabs(BY_KEY["taxonomy"], self.user, "/taxonomy/"), [])
        self.assertEqual(section_menu_tabs(BY_KEY["ai"], self.user, "/tools/classify/"), [])

        # Play and Account & settings never render a sidebar submenu
        self.assertEqual(section_menu_tabs(BY_KEY["game"], self.user, "/game/leaderboard/"), [])
        self.assertEqual(section_menu_tabs(BY_KEY["account"], self.user, "/accounts/me/"), [])

    def test_explicit_grant_and_deny_are_honored(self):
        target = User.objects.create_user("submenu-grant-user", password="pw")
        AreaGrant.objects.create(user=target, area=BOXES, allowed=True)
        AreaGrant.objects.create(user=target, area=UPLOAD, allowed=True)
        AreaGrant.objects.create(user=target, area=BULK_VALIDATE, allowed=False)
        AreaGrant.objects.create(user=target, area=MY_DATA, allowed=False)
        target = self._fresh(target)

        images_tabs = section_menu_tabs(BY_KEY["images"], target, "/tools/annotate/")
        self.assertEqual([t["key"] for t in images_tabs], ["browse", "annotate", "data"])
        self.assertNotIn("bulk_validate", [t["key"] for t in images_tabs])
        self.assertEqual([t["key"] for t in images_tabs if t["current"]], ["annotate"])
        self.assertEqual(images_tabs[1]["url"], reverse("tool_annotate"))
        self.assertEqual(images_tabs[1]["testid"], "sidenav-tab-images-annotate")

        self.assertEqual(section_menu_tabs(BY_KEY["game"], target, "/game/"), [])
        self.assertEqual(section_menu_tabs(BY_KEY["account"], target, "/accounts/me/"), [])

    def test_superuser_gets_all_tabs_in_every_submenu_section_except_game_and_account(self):
        expected = {
            "images": ["browse", "annotate", "bulk_validate", "coverage", "data"],
            "taxonomy": ["browse", "edit", "data"],
            "samples": ["browse", "storage", "names", "compare", "data"],
            "ai": ["identify", "key", "predictions"],
        }
        for key, tab_keys in expected.items():
            with self.subTest(section=key):
                tabs = section_menu_tabs(BY_KEY[key], self.superuser, "/")
                self.assertEqual([t["key"] for t in tabs], tab_keys)
                self.assertTrue(all(not t["current"] for t in tabs))

        # Play and Account & settings never expose a sidebar submenu, even for superusers, while their in-page tab strips stay intact
        self.assertEqual(section_menu_tabs(BY_KEY["game"], self.superuser, "/game/"), [])
        self.assertEqual(
            [t["key"] for t in site_sections.section_tabs("/game/", self.superuser)],
            ["play", "statistics", "unlocks", "history", "settings"],
        )
        self.assertEqual(section_menu_tabs(BY_KEY["account"], self.superuser, "/accounts/me/"), [])
        self.assertEqual(
            [t["key"] for t in site_sections.section_tabs("/accounts/me/", self.superuser)],
            ["account", "data", "access_requests", "access", "site_notice"],
        )


class RenderedSidebarFlyoutAndMobileDrawerTests(PageBehaviourCase):
    def _fresh(self, user):
        return User.objects.get(pk=user.pk)

    def test_anonymous_user_sees_no_flyouts_or_restricted_links(self):
        html = self.client.get(reverse("beetles_image_browser")).content.decode("utf-8")
        parsed = _parse_nav(html)
        self.assertEqual(parsed.flyouts, {})
        self.assertEqual(parsed.mobile_subnavs, {})
        for forbidden in (reverse("tool_annotate"), reverse("bulk_validate"), reverse("access_switches")):
            self.assertNotIn(f'href="{forbidden}"', html)

    def test_regular_user_sees_only_permitted_multi_tab_flyouts_and_mobile_subnavs(self):
        self.client.force_login(self.user)
        html = self.client.get(reverse("beetles_image_browser")).content.decode("utf-8")
        parsed = _parse_nav(html)

        # Images, Taxonomy, and AI each have only 1 permitted tab; Play and Account & settings disable sidebar submenus
        for without_sub in ("images", "taxonomy", "ai", "game", "account"):
            self.assertNotIn(without_sub, parsed.flyouts)
            self.assertNotIn(without_sub, parsed.mobile_subnavs)
            self.assertNotIn(without_sub, parsed.mobile_toggles)
        self.assertIn(f'href="{reverse("my_account")}"', html)

    def test_user_granted_boxes_sees_annotate_in_images_flyout_and_mobile_drawer(self):
        target = User.objects.create_user("boxes-user", password="pw")
        AreaGrant.objects.create(user=target, area=BOXES, allowed=True)
        self.client.force_login(self._fresh(target))

        html = self.client.get(reverse("beetles_image_browser")).content.decode("utf-8")
        parsed = _parse_nav(html)

        self.assertIn("images", parsed.flyouts)
        img_links = parsed.flyouts["images"]["links"]
        self.assertEqual([l["testid"] for l in img_links], ["sidenav-tab-images-browse", "sidenav-tab-images-annotate"])
        annotate_link = img_links[1]
        self.assertEqual(annotate_link["href"], reverse("tool_annotate"))
        self.assertEqual(annotate_link["label"], "Annotate")
        self.assertEqual(annotate_link["role"], "menuitem")
        self.assertIsNone(annotate_link["aria_current"])
        self.assertEqual(img_links[0]["aria_current"], "page")
        self.assertIn("is-current", img_links[0]["classes"])

        # Mobile drawer has Images expanded because we are on /beetles/
        self.assertIn("images", parsed.mobile_subnavs)
        self.assertNotIn("hidden", parsed.mobile_subnavs["images"]["attrs"])
        self.assertEqual(parsed.mobile_toggles["images"].get("aria-expanded"), "true")
        mobile_img_links = parsed.mobile_subnavs["images"]["links"]
        self.assertEqual([l["href"] for l in mobile_img_links], [reverse("beetles_image_browser"), reverse("tool_annotate")])
        self.assertEqual(mobile_img_links[0]["aria_current"], "page")

    def test_user_granted_bulk_validate_sees_multi_validate_in_images_flyout(self):
        target = User.objects.create_user("bulkval-user", password="pw")
        AreaGrant.objects.create(user=target, area=BULK_VALIDATE, allowed=True)
        self.client.force_login(self._fresh(target))

        html = self.client.get(reverse("image_browser")).content.decode("utf-8")
        parsed = _parse_nav(html)
        self.assertIn("images", parsed.flyouts)
        links = parsed.flyouts["images"]["links"]
        self.assertEqual(
            [(l["testid"], l["href"], l["label"]) for l in links],
            [
                ("sidenav-tab-images-browse", reverse("beetles_image_browser"), "Image browser"),
                ("sidenav-tab-images-bulk_validate", reverse("bulk_validate"), "Multi-validate"),
            ],
        )

    def test_explicitly_denied_tab_is_absent_from_flyout_and_mobile_drawer(self):
        target = User.objects.create_user("deny-tab-user", password="pw")
        AreaGrant.objects.create(user=target, area=BOXES, allowed=True)
        AreaGrant.objects.create(user=target, area=UPLOAD, allowed=True)
        AreaGrant.objects.create(user=target, area=BULK_VALIDATE, allowed=False)
        AreaGrant.objects.create(user=target, area=MY_DATA, allowed=False)
        self.client.force_login(self._fresh(target))

        html = self.client.get(reverse("beetles_image_browser")).content.decode("utf-8")
        parsed = _parse_nav(html)

        img_testids = [l["testid"] for l in parsed.flyouts["images"]["links"]]
        self.assertNotIn("sidenav-tab-images-bulk_validate", img_testids)
        self.assertIn("sidenav-tab-images-browse", img_testids)
        self.assertIn("sidenav-tab-images-annotate", img_testids)
        self.assertIn("sidenav-tab-images-data", img_testids)

        mobile_img_testids = [l["testid"] for l in parsed.mobile_subnavs["images"]["links"]]
        self.assertNotIn("mobile-sidenav-tab-images-bulk_validate", mobile_img_testids)

        # Account now has only 1 permitted tab (Profile) -> NO flyout and NO mobile subnav
        self.assertNotIn("account", parsed.flyouts)
        self.assertNotIn("account", parsed.mobile_subnavs)

    def test_superuser_sees_all_section_flyouts_except_game_and_account(self):
        self.client.force_login(self.superuser)
        html = self.client.get(reverse("tool_annotate")).content.decode("utf-8")
        parsed = _parse_nav(html)

        for key in ("images", "taxonomy", "ai"):
            self.assertIn(key, parsed.flyouts)
            self.assertIn(key, parsed.mobile_subnavs)
            self.assertEqual(parsed.flyouts[key]["attrs"].get("role"), "menu")
            self.assertIn("hidden", parsed.flyouts[key]["attrs"])

        # Play and Account & settings link directly with no sidebar flyout or mobile subnav
        for direct_key, url_name in (("game", "game_home"), ("account", "my_account")):
            self.assertNotIn(direct_key, parsed.flyouts)
            self.assertNotIn(direct_key, parsed.mobile_subnavs)
            self.assertNotIn(direct_key, parsed.mobile_toggles)
            self.assertIn(f'href="{reverse(url_name)}"', html)

        # Current page (/tools/annotate/) marks Annotate as current inside Images flyout and mobile drawer
        img_current = [l["testid"] for l in parsed.flyouts["images"]["links"] if l["aria_current"] == "page"]
        self.assertEqual(img_current, ["sidenav-tab-images-annotate"])
        mobile_img_current = [l["testid"] for l in parsed.mobile_subnavs["images"]["links"] if l["aria_current"] == "page"]
        self.assertEqual(mobile_img_current, ["mobile-sidenav-tab-images-annotate"])

        # AI flyout includes Key for superusers
        ai_testids = [l["testid"] for l in parsed.flyouts["ai"]["links"]]
        self.assertEqual(ai_testids, ["sidenav-tab-ai-identify", "sidenav-tab-ai-key", "sidenav-tab-ai-predictions"])

    def test_ai_key_is_never_shown_in_sidebar_flyout_for_non_superusers(self):
        target = User.objects.create_user("pred-only-user", password="pw")
        AreaGrant.objects.create(user=target, area=PREDICTIONS, allowed=True)
        AreaGrant.objects.create(user=target, area="ai_key", allowed=True)
        self.client.force_login(self._fresh(target))

        html = self.client.get(reverse("tool_classify")).content.decode("utf-8")
        parsed = _parse_nav(html)
        self.assertEqual(
            [l["testid"] for l in parsed.flyouts["ai"]["links"]],
            ["sidenav-tab-ai-identify", "sidenav-tab-ai-predictions"],
        )
        self.assertNotIn("sidenav-tab-ai-key", html)
        self.assertNotIn("mobile-sidenav-tab-ai-key", html)

    def test_account_page_keeps_in_page_tabs_without_sidebar_or_mobile_submenu(self):
        self.client.force_login(self.superuser)
        html = self.client.get(reverse("access_switches")).content.decode("utf-8")
        parsed = _parse_nav(html)

        self.assertNotIn("account", parsed.flyouts)
        self.assertNotIn("account", parsed.mobile_subnavs)
        self.assertNotIn("account", parsed.mobile_toggles)
        self.assertIn('data-testid="tab-account-access"', html)
        self.assertIn('data-testid="tab-account-account"', html)


class SidebarFlyoutAssetAndStyleGuardTests(SimpleTestCase):
    def test_flyout_css_and_js_controller_present_in_base(self):
        base = BASE_HTML.read_text(encoding="utf-8")
        parsed = _parse_nav(base)
        combined_js = "\n".join(parsed.scripts)

        # Fixed positioning + viewport z-index + hover bridge + expanded rail lock (no header title inside flyouts)
        self.assertNotIn("sidenav-flyout-title", base)
        for marker in (
            ".sidenav-flyout {",
            "position: fixed;",
            "left: 16rem;",
            "z-index: 65;",
            ".sidenav-flyout::before {",
            "#sidenav.sidenav-flyout-open {",
            ".sidenav-item > a {",
            "#sidenav-footer > div.sidenav-item {",
            "@media (max-width: 1023px)",
        ):
            self.assertIn(marker, base)

        # JS handles hover, keyboard focus, Escape, mobile accordion toggle, and bfcache pageshow
        for js_marker in (
            "sidenav-flyout-open",
            "mouseenter",
            "focusin",
            "focusout",
            "Escape",
            "ArrowRight",
            "data-mobile-subnav-toggle",
            "pageshow",
            "(min-width: 1024px)",
        ):
            self.assertIn(js_marker, combined_js)
