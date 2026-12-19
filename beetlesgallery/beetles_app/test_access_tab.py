"""
Account -> Access (access_tab_views.py): superusers see every switch, change a default after being told what it
does, see who has what (filtered, and as CSV) and the log of changes. Nobody else opens it or changes anything.
"""
import csv
import io
import re

from django.contrib.auth import get_user_model
from django.test import Client
from django.urls import reverse

from beetlesgallery.beetles_app import access_switches, areas
from beetlesgallery.beetles_app.access_switches import GIVEN, TAKEN
from beetlesgallery.beetles_app.areas import ACCOUNTS, TICKED
from beetlesgallery.beetles_app.models import AccessChange, AccessDefault, AreaGrant
from beetlesgallery.beetles_app.testing import PageBehaviourCase

User = get_user_model()
URL = "/tools/access/"


class AccessTabCase(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        self.basic = User.objects.create_user("basic", password="pw")
        self.client.force_login(self.superuser)

    def level(self, key):
        return areas.current_levels()[key]

    def set(self, key, level, **more):
        return self.client.post(URL, {"switch": key, "level": level, "confirmed": "yes", **more})


class WhoMayTests(AccessTabCase):
    def test_the_addresses(self):
        self.assertEqual(reverse("access_switches"), URL)
        self.assertEqual(reverse("access_csv"), "/tools/access/who-has-what.csv")

    def test_only_superusers_open_the_page_and_the_csv(self):
        for url in (URL, reverse("access_csv")):
            self.client.logout()
            self.assertRedirectsToLogin(self.client.get(url))
            for user in (self.basic, self.staff):
                self.client.force_login(user)
                self.assertRedirectsToLogin(self.client.get(url))
            self.client.force_login(self.superuser)
            self.assertEqual(self.client.get(url).status_code, 200)

    def test_nobody_else_changes_a_default(self):
        AreaGrant.objects.create(user=self.basic, area="site_notice")   # even with every site tool they could be given
        for user in (None, self.basic, self.staff):
            self.client.logout()
            if user:
                self.client.force_login(user)
            self.assertRedirectsToLogin(self.set("boxes", ACCOUNTS))
            self.assertRedirectsToLogin(self.set("details", TICKED))
        self.assertFalse(AccessDefault.objects.exists())
        self.assertFalse(AccessChange.objects.exists())
        self.assertEqual((self.level("boxes"), self.level("details")), (TICKED, ACCOUNTS))

    def test_a_change_needs_the_sites_own_form(self):
        strict = Client(enforce_csrf_checks=True)
        strict.force_login(self.superuser)
        # Browser HTML POST without CSRF token redirects cleanly via friendly CSRF handler without applying the change
        res = strict.post(URL, {"switch": "boxes", "level": ACCOUNTS, "confirmed": "yes"})
        self.assertEqual(res.status_code, 302)
        self.assertFalse(AccessDefault.objects.exists())
        # AJAX POST without CSRF token returns 403 JSON
        ajax_res = strict.post(
            URL,
            {"switch": "boxes", "level": ACCOUNTS, "confirmed": "yes"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(ajax_res.status_code, 403)
        self.assertFalse(AccessDefault.objects.exists())
        self.assertContains(strict.get(URL, {"switch": "boxes", "level": ACCOUNTS}), "csrfmiddlewaretoken")

    def test_asking_changes_nothing(self):
        self.assertEqual(self.client.get(URL, {"switch": "boxes", "level": ACCOUNTS, "confirmed": "yes"}).status_code, 200)
        self.assertEqual(self.level("boxes"), TICKED)
        self.assertFalse(AccessDefault.objects.exists())

    def test_the_tab_and_the_account_page_link_to_it_for_superusers_only(self):
        page = self.client.get(reverse("my_account"))
        self.assertContains(page, 'data-testid="tab-account-access">Permissions</a>')
        self.client.force_login(self.staff)
        page = self.client.get(reverse("my_account"))
        self.assertNotContains(page, 'data-testid="tab-account-access"')


class ListTests(AccessTabCase):
    def test_every_switch_is_listed_by_section_and_tab_with_its_default(self):
        page = self.client.get(URL).content.decode()
        self.assertEqual(page.count('data-testid="switch-row"'), len(areas.SWITCHES))
        self.assertEqual(page.count('data-testid="switch-group"'), len(areas.PAGES))
        for switch in areas.SWITCHES:
            self.assertIn(f'data-switch="{switch.key}"', page)
            self.assertIn(switch.label, page)
        for heading, _ in areas.PAGES:
            self.assertIn(heading, page)
        # a site-level tool has one default and no select; public switches offer Visitors too, others never do
        site_tools = sum(1 for s in areas.SWITCHES if s.site_tool)
        public_switches = sum(1 for s in areas.SWITCHES if areas.VISITORS in s.levels)
        self.assertEqual(page.count('data-testid="switch-level-fixed"'), site_tools)
        self.assertEqual(page.count('data-testid="switch-level"'), len(areas.SWITCHES) - site_tools)
        self.assertEqual(page.count(">Visitors too</option>"), public_switches)

    def test_the_people_a_switch_was_given_to_and_taken_from_link_to_their_window(self):
        AreaGrant.objects.create(user=self.basic, area="bulk_validate")
        AreaGrant.objects.create(user=self.basic, area="download", allowed=False)
        AreaGrant.objects.create(user=self.superuser, area="bulk_validate")   # a superuser has everything: not counted
        groups = {a["key"]: a for g in access_switches.switch_list() for a in g["areas"]}
        self.assertEqual([p["username"] for p in groups["bulk_validate"]["given"]], ["basic"])
        self.assertEqual([p["username"] for p in groups["upload"]["given"]], ["staff"])   # the curator of the test users
        self.assertEqual([p["username"] for p in groups["download"]["taken"]], ["basic"])
        self.assertEqual(groups["download"]["given"], [])
        page = self.client.get(URL).content.decode()
        self.assertIn("Given to 1", page)
        self.assertIn("Taken from 1", page)
        self.assertIn(f'href="{reverse("my_account")}?edit={self.basic.id}"', page)
        account = self.client.get(reverse("my_account"), {"edit": self.basic.id}).content.decode()
        self.assertIn(f'data-user-id="{self.basic.id}"', account)


class DefaultTests(AccessTabCase):
    def test_the_question_says_how_many_accounts_gain_or_lose(self):
        others = [User.objects.create_user(f"p{n}", password="pw") for n in range(4)]
        AreaGrant.objects.create(user=others[0], area="download")                  # given: keeps it
        AreaGrant.objects.create(user=others[1], area="download", allowed=False)   # taken away: stays without
        User.objects.create_user("off", password="pw", is_active=False)            # switched off: does not count
        effect = access_switches.effect_of("download", TICKED)
        accounts = User.objects.filter(is_active=True, is_superuser=False).count()
        self.assertEqual((effect["lose"], effect["gain"], effect["keep"], effect["without"]), (accounts - 2, 0, 1, 1))
        page = self.client.get(URL, {"switch": "download", "level": TICKED}).content.decode()
        self.assertIn('data-testid="default-question"', page)
        self.assertIn(f"<strong>{accounts - 2} accounts</strong> will lose it.", page)
        self.assertIn("1 account keeps it either way", page)
        self.assertIn("1 account stays without it", page)
        self.assertIn("Every account", page)
        self.assertEqual(self.level("download"), ACCOUNTS)

    def test_opening_counts_the_accounts_that_get_it_and_the_ones_that_have_it_through_another(self):
        AreaGrant.objects.create(user=self.basic, area="annotate")   # includes boxes
        effect = access_switches.effect_of("boxes", ACCOUNTS)
        accounts = User.objects.filter(is_active=True, is_superuser=False).count()
        have = AreaGrant.objects.filter(area__in=["boxes", "annotate"], user__is_superuser=False).values("user").distinct().count()
        self.assertEqual((effect["gain"], effect["lose"], effect["keep"]), (accounts - have, 0, have))
        page = self.client.get(URL, {"switch": "boxes", "level": ACCOUNTS}).content.decode()
        self.assertIn(f"<strong>{accounts - have} account", page)
        self.assertIn("will get it.", page)

    def test_opening_a_switch_says_which_other_one_people_need(self):
        effect = access_switches.effect_of("annotate", ACCOUNTS)
        self.assertEqual(effect["needs"], ["Edit bounding boxes"])
        self.assertContains(self.client.get(URL, {"switch": "annotate", "level": ACCOUNTS}), "This does not open")

    def test_no_question_for_what_cannot_be_or_already_is(self):
        for switch, level in (("site_notice", ACCOUNTS), ("boxes", "visitors"), ("boxes", TICKED), ("nothing", ACCOUNTS), ("", "")):
            with self.subTest(switch=switch, level=level):
                self.assertNotContains(self.client.get(URL, {"switch": switch, "level": level}), 'data-testid="default-question"')

    def test_confirming_changes_the_default_for_everybody_and_logs_it(self):
        self.assertTrue(areas.has_area(User.objects.get(pk=self.basic.pk), "download"))
        self.assertRedirects(self.set("download", TICKED), URL)
        self.assertEqual(self.level("download"), TICKED)
        self.assertFalse(areas.has_area(User.objects.get(pk=self.basic.pk), "download"))
        row = AccessDefault.objects.get(key="download")
        self.assertEqual((row.level, row.changed_by), (TICKED, self.superuser))
        change = AccessChange.objects.get()
        self.assertEqual((change.whole_site, change.person, change.person_name, change.switch, change.before, change.after,
                          change.by, change.via), (True, None, "", "download", ACCOUNTS, TICKED, self.superuser, "access"))
        page = self.client.get(URL).content.decode()
        self.assertIn("The whole site", page)
        self.assertIn("Every account &rarr; Only people I tick", page)

    def test_and_back_again(self):
        self.set("download", TICKED)
        self.set("download", ACCOUNTS)
        self.assertEqual(self.level("download"), ACCOUNTS)
        self.assertTrue(areas.has_area(User.objects.get(pk=self.basic.pk), "download"))
        self.assertEqual([(c.before, c.after) for c in AccessChange.objects.order_by("id")],
                         [(ACCOUNTS, TICKED), (TICKED, ACCOUNTS)])
        self.set("download", ACCOUNTS)   # already there: nothing more in the log
        self.assertEqual(AccessChange.objects.count(), 2)

    def test_a_change_that_was_not_confirmed_or_is_not_allowed_changes_nothing(self):
        self.client.post(URL, {"switch": "download", "level": TICKED})                       # not confirmed
        self.set("site_notice", ACCOUNTS)                                                    # a site-level tool
        self.set("boxes", "visitors")                                                        # never visitors
        self.set("nothing", ACCOUNTS)                                                        # not a switch
        self.set("download", "anything")
        self.assertFalse(AccessDefault.objects.exists())
        self.assertFalse(AccessChange.objects.exists())
        self.assertEqual({key: self.level(key) for key in areas.ALL_KEYS}, {s.key: s.default for s in areas.SWITCHES})
        with self.assertRaises(access_switches.Refused):
            access_switches.set_default("site_notice", ACCOUNTS, self.superuser)


class WhoHasWhatTests(AccessTabCase):
    def setUp(self):
        super().setUp()
        AreaGrant.objects.create(user=self.basic, area="annotate")
        AreaGrant.objects.create(user=self.basic, area="download", allowed=False)

    def cells(self, username, **filters):
        row = next(r for r in access_switches.who_has_what(**filters) if r["user"].username == username)
        return {cell["switch"].key: (cell["has"], cell["why"]) for cell in row["cells"]}

    def test_what_each_account_has_and_why(self):
        basic = self.cells("basic")
        self.assertEqual(basic["annotate"], (True, "given"))
        self.assertEqual(basic["boxes"], (True, "comes with Edit names and records"))
        self.assertEqual(basic["download"], (False, "taken away"))
        self.assertEqual(basic["details"], (True, "every account has it"))
        self.assertEqual(basic["upload"], (False, "not given"))
        self.assertTrue(all(cell == (True, "superuser") for cell in self.cells("super").values()))
        User.objects.filter(pk=self.basic.pk).update(is_active=False)
        levels = areas.current_levels()
        self.assertTrue(all(cell == (levels[key] == areas.VISITORS, "account switched off")
                            for key, cell in self.cells("basic").items()))

    def test_it_says_what_has_area_says(self):
        for row in access_switches.who_has_what():
            user = User.objects.get(pk=row["user"].pk)
            for cell in row["cells"]:
                self.assertEqual(cell["has"], areas.has_area(user, cell["switch"].key), (user.username, cell["switch"].key))

    def test_filters(self):
        self.assertEqual([r["user"].username for r in access_switches.who_has_what(person="BAS")], ["basic"])
        self.assertEqual(list(self.cells("basic", key="download")), ["download"])
        page = self.client.get(URL, {"person": "basic", "only": "download"}).content.decode()
        self.assertEqual(page.count('data-testid="who-row"'), 1)
        self.assertIn("Taken away", page)
        self.assertEqual(self.client.get(URL, {"only": "nothing"}).content.decode().count('data-testid="who-row"'), User.objects.count())

    def test_the_page_is_read_only(self):
        page = self.client.get(URL).content.decode()
        table = page[page.index('data-testid="who-table"'):page.index("Recent changes")]
        self.assertNotIn("<input", table)
        self.assertNotIn("<select", table)
        self.assertNotIn("<form", table)

    def test_the_csv(self):
        response = self.client.get(reverse("access_csv"))
        self.assertEqual(response["Content-Type"], "text/csv; charset=utf-8")
        self.assertIn("attachment", response["Content-Disposition"])
        rows = list(csv.DictReader(io.StringIO(response.content.decode())))
        self.assertEqual(len(rows), User.objects.count() * len(areas.SWITCHES))
        mine = {row["switch"]: row for row in rows if row["username"] == "basic"}
        self.assertEqual((mine["download"]["has_it"], mine["download"]["why"]), ("no", "taken away"))
        self.assertEqual((mine["annotate"]["has_it"], mine["annotate"]["label"], mine["annotate"]["section"]),
                         ("yes", "Edit names and records", "Images: Annotate"))
        self.assertNotIn("email", rows[0])
        filtered = list(csv.DictReader(io.StringIO(self.client.get(reverse("access_csv"), {"person": "basic", "only": "boxes"}).content.decode())))
        self.assertEqual([(row["username"], row["switch"]) for row in filtered], [("basic", "boxes")])
        self.assertEqual(self.client.post(reverse("access_csv")).status_code, 405)

    def test_a_name_cannot_start_a_formula_in_a_spreadsheet(self):
        self.assertEqual(access_switches.csv_cell("=1+1"), "'=1+1")
        self.assertEqual(access_switches.csv_cell("+plus"), "'+plus")
        self.assertEqual(access_switches.csv_cell("ada"), "ada")
        User.objects.create_user("@formula", password="pw")
        self.assertIn("'@formula,", self.client.get(reverse("access_csv")).content.decode())


class LogTests(AccessTabCase):
    def test_changes_from_every_place_are_listed_newest_first(self):
        access_switches.set_person(self.basic, {"upload": GIVEN}, self.superuser, access_switches.ACCOUNT)
        access_switches.set_person(self.basic, {"details": TAKEN}, self.superuser, access_switches.REQUEST)
        self.set("download", TICKED)
        rows = access_switches.recent_changes()
        self.assertEqual([(r.switch_label, r.before_label, r.after_label, r.via_label) for r in rows], [
            ("Downloads", "Every account", "Only people I tick", "Access tab"),
            ("Specimen pages", "As everyone", "Taken away", "Access request"),
            ("Upload new images", "As everyone", "Given", "Account page"),
        ])
        page = self.client.get(URL).content.decode()
        self.assertEqual(page.count('data-testid="access-log-row"'), 3)

    def test_a_line_still_reads_when_the_account_is_gone(self):
        gone = User.objects.create_user("gone", password="pw")
        access_switches.set_person(gone, {"upload": GIVEN}, self.superuser, access_switches.ACCOUNT)
        gone.delete()
        change = AccessChange.objects.get()
        self.assertEqual((change.person, change.person_name, change.whole_site), (None, "gone", False))
        self.assertContains(self.client.get(URL), "gone")


class StreamlinedWorkspaceTests(AccessTabCase):
    def test_grouped_sections_overview_cards_tabs_and_help_dialog(self):
        AreaGrant.objects.create(user=self.basic, area="bulk_validate")
        res = self.client.get(URL)
        self.assertEqual(res.status_code, 200)
        html = res.content.decode()

        # Overview stat cards, 4 workspace tabs, borderless help trigger & modal, scoped sub-tabs
        for testid in (
            "access-overview-cards",
            "overview-card-switches",
            "overview-card-who",
            "overview-card-assignments",
            "overview-card-changes",
            "access-tabs",
            "access-tab-switches",
            "access-tab-who",
            "access-tab-assignments",
            "access-tab-changes",
            "access-help-open",
            "access-help-dialog",
            "switches-toolbar",
            "switch-search",
            "switch-level-filter",
            "switch-section-pills",
            "switch-expand-toggle",
            "scoped-tab-images",
            "scoped-tab-taxa",
        ):
            self.assertIn(f'data-testid="{testid}"', html)

        # Switches grouped under top-level site sections (collapsed by default)
        expected_sections = []
        for g in areas.page_groups():
            if g["section"] not in expected_sections:
                expected_sections.append(g["section"])
        self.assertEqual(html.count('data-testid="switch-section"'), len(expected_sections))
        for sec_key in expected_sections:
            self.assertIn(f'data-section-key="{sec_key}"', html)

        # Parent-switch inclusion hint shown for child switches (e.g. boxes included via annotate)
        self.assertIn("Included via Edit names and records", html)

        # Overview stats counts accurately reflect site switches and non-superuser accounts with overrides
        stats = res.context["stats"]
        self.assertEqual(stats["switches_total"], len(areas.SWITCHES))
        self.assertEqual(
            stats["switches_visitors"] + stats["switches_accounts"] + stats["switches_ticked"],
            stats["switches_total"],
        )
        self.assertEqual(stats["accounts_total"], User.objects.count())
        self.assertGreaterEqual(stats["accounts_with_overrides"], 1)
        self.assertEqual(res.context["initial_tab"], "switches")

    def test_who_filters_open_who_tab_without_altering_total_accounts_stat(self):
        res = self.client.get(URL, {"person": "basic", "only": "download"})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.context["initial_tab"], "who")
        self.assertEqual(res.context["stats"]["accounts_total"], User.objects.count())
        html = res.content.decode()
        self.assertIn('data-initial-tab="who"', html)
        self.assertEqual(html.count('data-testid="who-row"'), 1)

    def test_default_question_stays_on_switches_tab_and_opens_target_section(self):
        res = self.client.get(URL, {"switch": "download", "level": TICKED})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.context["initial_tab"], "switches")
        sec = areas.BY_KEY["download"].section
        self.assertEqual(res.context["question_section"], sec)
        html = res.content.decode()
        self.assertIn('data-testid="default-question"', html)
        self.assertRegex(html, rf'data-section-key="{re.escape(sec)}"[^>]*\bopen\b')
