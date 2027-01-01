"""The site's sections (site_sections.py): who sees which tab, the strip, the menus, the home page and Pathogens."""
from types import SimpleNamespace

from django.contrib.auth.models import AnonymousUser
from django.template import Context
from django.test import SimpleTestCase
from django.urls import resolve, reverse

from beetlesgallery.beetles_app import areas, site_sections
from beetlesgallery.beetles_app.areas import (
    ACCESS_REQUESTS, AI_IDENTIFY, BOXES, BROWSE_IMAGES, BULK_FACTS, BULK_VALIDATE, COVERAGE, FACTS, FACTS_HOSTS,
    GAME_ADMIN, GAME_EXPERTISE, GAME_HISTORY, GAME_PLAY, GAME_STATISTICS, GAME_UNLOCKS, LOAD_DATA, MY_DATA,
    NOTICE, PREDICTIONS, SAMPLES_BROWSE, SAMPLES_BULK, SAMPLES_DOWNLOADS, SAMPLES_LOAD, SAMPLES_NAMES, SAMPLES_PRIVATE, SPECIES, TAXONOMY_BROWSE, TAXONOMY_EDIT_AREAS, UPDATE,
    UPLOAD,
)
from beetlesgallery.beetles_app.models import AreaGrant
from beetlesgallery.beetles_app.site_sections import (
    SECTIONS, TAB_CURRENT_KEY, TAB_URLS_KEY, find, may_open, section_tabs,
)
from beetlesgallery.beetles_app.templatetags.beetle_tags import nav_active, nav_home_active, nav_section_title
from beetlesgallery.beetles_app.testing import PageBehaviourCase

ACTIVE = "bg-gray-200 font-semibold"


def ctx(path, signed_in=True, **extra):
    user = SimpleNamespace(is_authenticated=signed_in)
    return Context({"request": SimpleNamespace(path=path, user=user), "user": user, "game_name": "Beetle Detective",
                    **extra})


def keys(tabs):
    return [tab["key"] for tab in tabs]


class ListTests(SimpleTestCase):
    def test_every_url_name_resolves(self):
        for section in SECTIONS:
            for tab in section.tabs:
                with self.subTest(tab=tab.key):
                    url = reverse(tab.url_name)
                    self.assertEqual(find(url)[1], tab, url)   # each tab's own page is in that tab

    def test_menu_order_and_labels(self):
        self.assertEqual([s.key for s in SECTIONS if s.in_menu], ["images", "taxonomy", "samples", "ai", "game"])
        self.assertEqual([s.label for s in SECTIONS if s.in_menu][:4],
                         ["Images", "Taxonomy", "Samples", "AI identification"])

    def test_every_access_rule_is_data(self):
        known = {site_sections.EVERYONE, site_sections.ACCOUNT, site_sections.SUPERUSER,
                 BROWSE_IMAGES, BOXES, BULK_VALIDATE, COVERAGE, TAXONOMY_BROWSE, FACTS, TAXONOMY_EDIT_AREAS, AI_IDENTIFY,
                 PREDICTIONS, GAME_ADMIN, GAME_PLAY, GAME_STATISTICS, GAME_UNLOCKS, GAME_EXPERTISE, GAME_HISTORY,
                 SAMPLES_BROWSE, SAMPLES_PRIVATE, SAMPLES_NAMES, (SAMPLES_BROWSE, SAMPLES_NAMES, SAMPLES_DOWNLOADS), (SAMPLES_BULK, SAMPLES_LOAD, SAMPLES_DOWNLOADS), MY_DATA, ACCESS_REQUESTS, NOTICE, (UPLOAD, UPDATE), (BULK_FACTS, SPECIES, LOAD_DATA)}
        for section in SECTIONS:
            self.assertIn(section.access, known)
            for tab in section.tabs:
                self.assertIn(tab.access, known, tab.key)

    def test_every_controllable_tab_is_backed_by_an_access_switch(self):
        """Every tab except Profile (ACCOUNT), Permissions (SUPERUSER), and AI Key (SUPERUSER) is gated by an access switch."""
        fixed_tabs = {
            ("account", "account"): site_sections.ACCOUNT,
            ("account", "access"): site_sections.SUPERUSER,
            ("ai", "key"): site_sections.SUPERUSER,
        }
        for section in SECTIONS:
            for tab in section.tabs:
                pair = (section.key, tab.key)
                with self.subTest(tab=pair):
                    if pair in fixed_tabs:
                        self.assertEqual(tab.access, fixed_tabs[pair])
                    else:
                        keys_for_tab = tab.access if isinstance(tab.access, tuple) else (tab.access,)
                        self.assertTrue(keys_for_tab)
                        for key in keys_for_tab:
                            self.assertIn(key, areas.BY_KEY, f"Tab {pair} must use an access switch")

    def test_the_longest_prefix_wins(self):
        cases = {
            "/my-uploads/facts/": ("taxonomy", "data"),
            "/my-uploads/facts/12/": ("taxonomy", "data"),
            "/taxonomy/data/": ("taxonomy", "data"),
            "/taxonomy/load/": ("taxonomy", "data"),
            "/samples/storage/12/edit/": ("samples", "storage"),
            "/samples/names/12/": ("samples", "names"),
            "/samples/compare/": ("samples", "compare"),
            "/samples/data/load/12/": ("samples", "data"),
            "/samples/data/table/12/": ("samples", "data"),
            "/samples/edit-all/": ("samples", "browse"),
            "/samples/labels/": ("samples", "browse"),
            "/samples/data/darwin-core/": ("samples", "data"),
            "/my-uploads/": ("account", "data"),
            "/beetles/data/": ("images", "data"),
            "/upload/": ("images", "data"),
            "/updates/": ("images", "data"),
            "/beetles/0b0b0b0b-0000-0000-0000-000000000000/": ("images", "browse"),
            "/tools/annotate/": ("images", "annotate"),
            "/tools/bulk-validate/": ("images", "bulk_validate"),
            "/beetles/coverage/": ("images", "coverage"),
            "/taxonomy/species/X/": ("taxonomy", "browse"),
            "/taxonomy/edit/": ("taxonomy", "edit"),
            "/taxonomy/edits/": ("taxonomy", "edit"),
            "/tools/key/": ("ai", "key"),
            "/tools/predictions/0b0b0b0b-0000-0000-0000-000000000000/": ("ai", "predictions"),
            "/game/leaderboard/": ("game", "statistics"),
            "/game/report/": ("game", "statistics"),
            "/game/unlocks/": ("game", "unlocks"),
            "/game/expertise/": ("game", "statistics"),
            "/game/history/": ("game", "history"),
            "/game/rounds/0b0b0b0b-0000-0000-0000-000000000000/": ("game", "history"),
            "/game/settings/": ("game", "settings"),
            "/tools/site-notice/": ("account", "site_notice"),
            "/tools/access-requests/": ("account", "access_requests"),
            "/tools/access/": ("account", "access"),
            "/tools/access/who-has-what.csv": ("account", "access"),
            "/accounts/signup/": ("account", "account"),
        }
        for path, (section, tab) in cases.items():
            with self.subTest(path=path):
                found_section, found_tab = find(path)
                self.assertEqual((found_section.key, found_tab.key), (section, tab))

    def test_home_and_pathogens_belong_to_no_section(self):
        for path in ("/", "/team/", "/privacy/", "/interactions/", "/interactions/review/"):
            self.assertEqual(find(path), (None, None), path)

    def test_menu_marks_the_section_on_all_its_pages(self):
        self.assertEqual(nav_active(ctx("/tools/bulk-validate/"), "images"), ACTIVE)
        self.assertEqual(nav_active(ctx("/my-uploads/facts/"), "taxonomy"), ACTIVE)
        self.assertEqual(nav_active(ctx("/my-uploads/facts/"), "account"), "hover:bg-gray-200")
        self.assertEqual(nav_active(ctx("/tools/predictions/"), "ai"), ACTIVE)
        for key in ("images", "taxonomy", "ai", "game", "account"):
            self.assertEqual(nav_active(ctx("/interactions/"), key), "hover:bg-gray-200")
        self.assertEqual(nav_home_active(ctx("/privacy/")), ACTIVE)

    def test_phone_title(self):
        self.assertEqual(nav_section_title(ctx("/tools/annotate/")), "Images")
        self.assertEqual(nav_section_title(ctx("/my-uploads/facts/")), "Taxonomy")
        self.assertEqual(nav_section_title(ctx("/tools/predictions/")), "AI identification")
        self.assertEqual(nav_section_title(ctx("/game/")), "Play")
        self.assertEqual(nav_section_title(ctx("/my-uploads/")), "Account & settings")
        self.assertEqual(nav_section_title(ctx("/accounts/login/", signed_in=False)), "Sign in")
        self.assertEqual(nav_section_title(ctx("/interactions/")), "Pathogens")


class WhoSeesWhichTabTests(PageBehaviourCase):
    def grant(self, *areas):
        for key in areas:
            AreaGrant.objects.create(user=self.user, area=key)
        if hasattr(self.user, "_granted_areas"):
            del self.user._granted_areas

    def test_signed_out_and_basic_see_no_strip(self):
        """Outside Account and Play (where every signed-in player has section tabs), signed-out and basic accounts see no strip."""
        for user in (AnonymousUser(), self.user):
            for section in [s for s in SECTIONS if s.key not in ("account", "game") or not user.is_authenticated]:
                for tab in section.tabs:
                    with self.subTest(user=str(user), tab=tab.key):
                        self.assertEqual(section_tabs(reverse(tab.url_name), user), [])

    def test_one_area_at_a_time_adds_exactly_its_tab(self):
        cases = {
            BOXES: ("/beetles/", ["browse", "annotate"]),
            BULK_VALIDATE: ("/beetles/", ["browse", "bulk_validate"]),
            UPLOAD: ("/beetles/", ["browse", "data"]),
            UPDATE: ("/beetles/", ["browse", "data"]),
            FACTS: ("/taxonomy/", ["browse", "edit"]),
            FACTS_HOSTS: ("/taxonomy/", ["browse", "edit"]),
            BULK_FACTS: ("/taxonomy/", ["browse", "data"]),
            SPECIES: ("/taxonomy/", ["browse", "edit", "data"]),
            LOAD_DATA: ("/taxonomy/", ["browse", "data"]),
            PREDICTIONS: ("/tools/classify/", ["identify", "predictions"]),
            ACCESS_REQUESTS: ("/accounts/me/", ["account", "data", "access_requests"]),
            NOTICE: ("/accounts/me/", ["account", "data", "site_notice"]),
        }
        for key, (path, expected) in cases.items():
            AreaGrant.objects.filter(user=self.user).delete()
            self.grant(key)
            with self.subTest(area=key):
                self.assertEqual(keys(section_tabs(path, self.user)), expected)
                others = [p for k, (p, _) in cases.items() if k != key and p != path and p != "/accounts/me/"]
                self.assertEqual([p for p in others if section_tabs(p, self.user)], [])

    def test_signed_out_sees_no_account_strip(self):
        self.assertEqual(section_tabs("/accounts/login/", AnonymousUser()), [])

    def test_basic_account_has_account_and_data_tabs_only(self):
        self.assertEqual(keys(section_tabs("/accounts/me/", self.user)), ["account", "data"])

    def test_superuser_sees_everything(self):
        su = self.superuser
        self.assertEqual(keys(section_tabs("/beetles/", su)), ["browse", "annotate", "bulk_validate", "coverage", "data"])
        self.assertEqual(keys(section_tabs("/taxonomy/", su)), ["browse", "edit", "data"])
        self.assertEqual(keys(section_tabs("/tools/classify/", su)), ["identify", "key", "predictions"])
        self.assertEqual(keys(section_tabs("/accounts/me/", su)),
                         ["account", "data", "access_requests", "access", "site_notice"])
        self.assertEqual(keys(section_tabs("/game/", self.user)),
                         ["play", "statistics", "unlocks", "history"])
        self.assertEqual(keys(section_tabs("/game/", su)),
                         ["play", "statistics", "unlocks", "history", "settings"])

    def test_a_tab_shows_exactly_when_its_page_opens(self):
        """may_open agrees with each view: a hidden tab's page refuses, a shown tab's page answers."""
        self.grant(BOXES, PREDICTIONS)
        self.client.force_login(self.user)
        for section in SECTIONS:
            for tab in section.tabs:
                with self.subTest(tab=tab.key):
                    status = self.client.get(reverse(tab.url_name)).status_code
                    self.assertEqual(may_open(self.user, tab), status == 200, status)

    def test_the_current_tab_and_the_override_hook(self):
        su = self.superuser
        tabs = section_tabs("/beetles/0b0b0b0b-0000-0000-0000-000000000000/", su)
        self.assertEqual([t["key"] for t in tabs if t["current"]], ["browse"])
        tabs = section_tabs("/taxonomy/species/X/", su, {TAB_URLS_KEY: {"browse": "?edit=1"},
                                                         TAB_CURRENT_KEY: "data"})
        self.assertEqual(tabs[0]["url"], "?edit=1")
        self.assertEqual([t["key"] for t in tabs if t["current"]], ["data"])
        self.assertEqual(next(t for t in tabs if t["key"] == "data")["url"], reverse("taxonomy_data"))


class PageTests(PageBehaviourCase):
    def test_strip_drawn_only_with_two_tabs(self):
        self.client.force_login(self.user)
        self.assertNotIn('data-testid="page-tabs"', self.client.get(reverse("beetles_image_browser")).content.decode())
        AreaGrant.objects.create(user=self.user, area=BOXES)
        page = self.client.get(reverse("beetles_image_browser")).content.decode()
        self.assertIn('data-testid="page-tabs"', page)
        self.assertIn('data-testid="tab-images-annotate"', page)
        self.assertNotIn('data-testid="tab-images-bulk_validate"', page)

    def test_annotate_draws_the_strip_once(self):
        self.client.force_login(self.superuser)
        page = self.client.get(reverse("tool_annotate")).content.decode()
        self.assertEqual(page.count('data-testid="page-tabs"'), 1)

    def test_home_buttons_and_the_only_pathogens_link(self):
        page = self.client.get(reverse("image_browser")).content.decode()
        for key in ("images", "taxonomy", "ai", "game"):
            self.assertIn(f'data-testid="home-section-{key}"', page)
        pathogens = reverse("interactions_preview")
        self.assertEqual(page.count(f'href="{pathogens}"'), 1)
        self.assertIn('data-testid="home-pathogens-link"', page)
        self.assertNotIn('data-testid="home-pathogens-preview-banner"', page)
        self.assertNotIn(">Preview</span>", page)

    def test_no_menu_links_to_pathogens(self):
        self.client.force_login(self.superuser)
        pathogens = reverse("interactions_preview")
        for name in ("beetles_image_browser", "taxonomy_browser", "tool_classify", "my_account", "data_management"):
            with self.subTest(page=name):
                self.assertNotIn(f'href="{pathogens}"', self.client.get(reverse(name)).content.decode())
        page = self.client.get(pathogens).content.decode()
        menus = page[page.index('id="sidenavWrap"'):page.index("</aside>")]
        self.assertNotIn(f'href="{pathogens}"', menus)
        self.assertNotIn(ACTIVE, menus)
        self.assertEqual(resolve(pathogens).url_name, "interactions_preview")
