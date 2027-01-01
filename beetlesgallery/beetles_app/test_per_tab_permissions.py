"""
Superuser per-tab permissions control across every controllable section and tab of the site.

Verifies that superusers can individually grant, revoke, and configure defaults for every
controllable tab (including Game: Statistics/Unlocks/Expertise/History and Account: My data)
via Account -> Profile -> Edit user and Account -> Permissions, that AI: Key stays strictly
superuser-only and never appears as a grantable checkbox, and that both the rendered tab strip
and the underlying endpoints enforce each rule cleanly.
"""
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone

from beetlesgallery.beetles_app import access_switches, areas, site_sections
from beetlesgallery.beetles_app.access_switches import EVERYONE, GIVEN, TAKEN
from beetlesgallery.beetles_app.areas import ACCOUNTS, TICKED, VISITORS
from beetlesgallery.beetles_app.models import AreaGrant, GameRound
from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_beetle, make_image, make_taxon

User = get_user_model()


class PerTabPermissionsTests(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        self.target = User.objects.create_user("tab-tester", password="pw")

    def _edit_user(self, target, **fields):
        self.client.force_login(self.superuser)
        data = {
            "action_edit_user": "1",
            "user_id": target.id,
            "username": target.username,
            "role": "standard",
            "is_active": "on",
            **fields,
        }
        return self.client.post(reverse("my_account"), data)

    def _fresh(self, user):
        return User.objects.get(pk=user.pk)

    def test_edit_user_modal_and_permissions_page_list_every_section_and_tab(self):
        expected_headings = [
            "Images: Image browser",
            "Images: Annotate",
            "Images: Multi-validate",
            "Images: Coverage",
            "Images: Data",
            "Taxonomy: Taxonomy browser",
            "Taxonomy: Edit",
            "Taxonomy: Data",
            "Samples: Browse",
            "Samples: Names",
            "Samples: Data",
            "AI: Identify",
            "AI: Data",
            "Game: Play",
            "Game: Statistics",
            "Game: Unlocks",
            "Game: History",
            "Game: Settings",
            "Account: My data",
            "Account: Requests",
            "Account: Notice",
            "Pathogens: Records",
        ]
        self.assertEqual([g["page"] for g in areas.page_groups()], expected_headings)

        self.client.force_login(self.superuser)
        account_html = self.client.get(reverse("my_account")).content.decode("utf-8")
        permissions_html = self.client.get(reverse("access_switches")).content.decode("utf-8")
        for heading in expected_headings:
            with self.subTest(heading=heading):
                self.assertIn(heading, account_html)
                self.assertIn(heading, permissions_html)

        # AI: Key is superuser-only and never appears as a grantable switch; the 5 READING switches are 3-way selects
        self.assertNotIn('name="areas" value="ai_key"', account_html)
        self.assertNotIn("AI: Key", account_html)
        self.assertNotIn("AI: Key", permissions_html)
        for key in (
            areas.GAME_STATISTICS,
            areas.GAME_UNLOCKS,
            areas.GAME_EXPERTISE,
            areas.GAME_HISTORY,
            areas.MY_DATA,
        ):
            self.assertIn(f'name="switch_{key}"', account_html)

    def test_ai_key_is_superuser_only_and_not_grantable_via_edit_user_form(self):
        # Standard user does not see Key tab and gets 403 on all Key endpoints
        self.client.force_login(self.target)
        self.assertNotIn('data-testid="tab-ai-key"', self.client.get(reverse("tool_classify")).content.decode("utf-8"))
        self.assertEqual(self.client.get(reverse("ai_key")).status_code, 403)
        self.assertEqual(self.client.post(reverse("ai_key_step"), "{}", content_type="application/json").status_code, 403)
        self.assertEqual(self.client.get(reverse("ai_key_tree")).status_code, 403)

        # Submitting ai_key through Edit user is ignored and grants nothing
        self._edit_user(self.target, areas=["ai_key"])
        self.assertFalse(AreaGrant.objects.filter(user=self.target, area="ai_key").exists())

        # Even a stale legacy AreaGrant(area="ai_key") does not unlock the tab or endpoints
        AreaGrant.objects.create(user=self.target, area="ai_key", allowed=True, granted_by=self.superuser)
        self.client.force_login(self._fresh(self.target))
        self.assertNotIn('data-testid="tab-ai-key"', self.client.get(reverse("tool_classify")).content.decode("utf-8"))
        self.assertEqual(self.client.get(reverse("ai_key")).status_code, 403)
        self.assertEqual(self.client.post(reverse("ai_key_step"), "{}", content_type="application/json").status_code, 403)
        self.assertEqual(self.client.get(reverse("ai_key_tree")).status_code, 403)

        # Superuser sees Key tab and opens all Key endpoints
        self.client.force_login(self.superuser)
        classify_html = self.client.get(reverse("tool_classify")).content.decode("utf-8")
        self.assertIn('data-testid="tab-ai-key"', classify_html)
        self.assertEqual(self.client.get(reverse("ai_key")).status_code, 200)
        self.assertEqual(self.client.post(reverse("ai_key_step"), "{}", content_type="application/json").status_code, 200)
        self.assertEqual(self.client.get(reverse("ai_key_tree")).status_code, 200)

    def test_superuser_can_toggle_each_play_tab_independently_via_edit_user_form(self):
        taxon = make_taxon(valid_species_id="TAB-1", scientific_name="Tabula prima", genus="Tabula")
        beetle = make_beetle(image=make_image(), taxon=taxon, bbox="validated")
        finished_round = GameRound.objects.create(
            player=self.target,
            mode="classify",
            items=[{"a": str(beetle.id), "b": None, "check": False, "flip": False}],
            finished_at=timezone.now(),
        )

        # (switch_key, tab_key, anchor_url_name, owned_urls, sibling_urls)
        cases = [
            (
                areas.GAME_STATISTICS,
                "statistics",
                "game_home",
                [
                    reverse("game_leaderboard"),
                    reverse("game_report"),
                    reverse("game_profile", args=[self.target.id]),
                ],
                [reverse("game_home"), reverse("game_unlocks"), f"{reverse('game_expertise')}?panel=1", reverse("game_history")],
            ),
            (
                areas.GAME_UNLOCKS,
                "unlocks",
                "game_home",
                [reverse("game_unlocks")],
                [reverse("game_home"), reverse("game_leaderboard"), f"{reverse('game_expertise')}?panel=1", reverse("game_history")],
            ),
            (
                areas.GAME_HISTORY,
                "history",
                "game_home",
                [
                    reverse("game_history"),
                    reverse("game_checked"),
                    reverse("game_round_review", args=[finished_round.id]),
                ],
                [reverse("game_home"), reverse("game_leaderboard"), reverse("game_unlocks"), f"{reverse('game_expertise')}?panel=1"],
            ),
            (
                areas.GAME_PLAY,
                "play",
                "game_leaderboard",
                [reverse("game_home")],
                [reverse("game_leaderboard"), reverse("game_unlocks"), f"{reverse('game_expertise')}?panel=1", reverse("game_history")],
            ),
        ]

        for switch_key, tab_key, anchor_name, owned_urls, sibling_urls in cases:
            with self.subTest(switch=switch_key):
                # Take away just this one tab
                self._edit_user(self.target, **{f"switch_{switch_key}": TAKEN})
                self.client.force_login(self._fresh(self.target))

                anchor_html = self.client.get(reverse(anchor_name)).content.decode("utf-8")
                self.assertNotIn(f'data-testid="tab-game-{tab_key}"', anchor_html)

                for url in owned_urls:
                    self.assertEqual(self.client.get(url).status_code, 403, url)
                for url in sibling_urls:
                    self.assertEqual(self.client.get(url).status_code, 200, url)

                # Smart routing: when Play is taken away, Play section routes directly to Statistics
                if switch_key == areas.GAME_PLAY:
                    self.assertEqual(
                        site_sections.section_url(site_sections.BY_KEY["game"], self._fresh(self.target)),
                        reverse("game_leaderboard"),
                    )
                    # game_taxa still serves Statistics and Unlocks filters
                    self.assertNotEqual(self.client.get(reverse("game_taxa")).status_code, 403)

                # Restore to As everyone
                self._edit_user(self.target, **{f"switch_{switch_key}": EVERYONE})
                self.client.force_login(self._fresh(self.target))
                restored_html = self.client.get(reverse(anchor_name)).content.decode("utf-8")
                self.assertIn(f'data-testid="tab-game-{tab_key}"', restored_html)
                self.assertIn(self.client.get(owned_urls[0]).status_code, (200, 302))

    def test_superuser_can_hide_and_restore_my_data_tab_via_edit_user_form(self):
        # Default: Profile and My data tabs both show, and My data + /events/ return 200
        self.client.force_login(self.target)
        account_html = self.client.get(reverse("my_account")).content.decode("utf-8")
        self.assertIn('data-testid="tab-account-account"', account_html)
        self.assertIn('data-testid="tab-account-data"', account_html)
        self.assertEqual(self.client.get(reverse("data_management")).status_code, 200)
        self.assertEqual(self.client.get(reverse("stream_updates")).status_code, 200)

        # Take away My data while granting Notice so the Account tab strip still draws
        self._edit_user(self.target, areas=[areas.NOTICE], switch_my_data=TAKEN)
        self.client.force_login(self._fresh(self.target))
        account_html = self.client.get(reverse("my_account")).content.decode("utf-8")
        self.assertIn('data-testid="tab-account-account"', account_html)
        self.assertIn('data-testid="tab-account-site_notice"', account_html)
        self.assertNotIn('data-testid="tab-account-data"', account_html)
        self.assertEqual(self.client.get(reverse("data_management")).status_code, 403)
        self.assertEqual(self.client.get(reverse("stream_updates")).status_code, 403)
        self.assertEqual(self.client.get(reverse("my_account")).status_code, 200)

        # Take away Notice too: with only Profile left, no tab strip is drawn
        self._edit_user(self.target, switch_my_data=TAKEN)
        self.client.force_login(self._fresh(self.target))
        self.assertNotIn('data-testid="page-tabs"', self.client.get(reverse("my_account")).content.decode("utf-8"))

        # Restore My data
        self._edit_user(self.target, switch_my_data=EVERYONE)
        self.client.force_login(self._fresh(self.target))
        self.assertIn('data-testid="tab-account-data"', self.client.get(reverse("my_account")).content.decode("utf-8"))
        self.assertEqual(self.client.get(reverse("data_management")).status_code, 200)
        self.assertEqual(self.client.get(reverse("stream_updates")).status_code, 200)

    def test_permissions_tab_sitewide_defaults_for_new_switches(self):
        self.client.force_login(self.superuser)

        # ai_key is no longer a switch and cannot be configured as a sitewide default
        for level in (TICKED, ACCOUNTS, VISITORS):
            with self.assertRaises(access_switches.Refused):
                access_switches.set_default("ai_key", level, self.superuser)

        # Each of the 5 new READING switches can be narrowed sitewide to TICKED and opened back to ACCOUNTS
        reading_switches = [
            (areas.GAME_STATISTICS, reverse("game_leaderboard")),
            (areas.GAME_UNLOCKS, reverse("game_unlocks")),
            (areas.GAME_EXPERTISE, f"{reverse('game_expertise')}?panel=1"),
            (areas.GAME_HISTORY, reverse("game_history")),
            (areas.MY_DATA, reverse("data_management")),
        ]
        granted_user = User.objects.create_user("tab-granted", password="pw")

        for key, url in reading_switches:
            with self.subTest(switch=key):
                access_switches.set_person(granted_user, {key: GIVEN}, self.superuser, access_switches.ACCOUNT)
                resp = self.client.post(
                    reverse("access_switches"),
                    {"switch": key, "level": TICKED, "confirmed": "yes"},
                )
                self.assertRedirects(resp, reverse("access_switches"))

                # Default account loses access
                self.client.force_login(self._fresh(self.target))
                self.assertEqual(self.client.get(url).status_code, 403)

                # Explicitly granted account keeps access
                self.client.force_login(self._fresh(granted_user))
                self.assertEqual(self.client.get(url).status_code, 200)

                # Superuser always keeps access
                self.client.force_login(self.superuser)
                self.assertEqual(self.client.get(url).status_code, 200)

                # Restore default to ACCOUNTS
                self.client.post(
                    reverse("access_switches"),
                    {"switch": key, "level": ACCOUNTS, "confirmed": "yes"},
                )
                self.client.force_login(self._fresh(self.target))
                self.assertEqual(self.client.get(url).status_code, 200)
                self.client.force_login(self.superuser)

    def test_every_controllable_tab_enforces_individual_grant_and_revoke(self):
        """Every switch-backed tab across all 5 sections agrees with its endpoint when granted or revoked."""
        # Representative switch for each controllable tab (in section/tab order)
        tab_cases = [
            ("images", "browse", areas.BROWSE_IMAGES, "beetles_image_browser", True),
            ("images", "annotate", areas.BOXES, "tool_annotate", False),
            ("images", "bulk_validate", areas.BULK_VALIDATE, "bulk_validate", False),
            ("images", "coverage", areas.COVERAGE, "images_coverage", False),
            ("images", "data", areas.UPLOAD, "images_data", False),
            ("taxonomy", "browse", areas.TAXONOMY_BROWSE, "taxonomy_browser", True),
            ("taxonomy", "edit", areas.FACTS, "taxonomy_edit", False),
            ("taxonomy", "data", areas.BULK_FACTS, "taxonomy_data", False),
            ("samples", "browse", areas.SAMPLES_BROWSE, "samples", False),
            ("samples", "storage", areas.SAMPLES_PRIVATE, "samples_storage", False),
            ("samples", "names", areas.SAMPLES_NAMES, "samples_names", False),
            ("samples", "compare", areas.SAMPLES_BROWSE, "samples_compare", False),
            ("samples", "data", areas.SAMPLES_BULK, "samples_data", False),
            ("samples", "data", areas.SAMPLES_LOAD, "samples_data", False),
            ("ai", "identify", areas.AI_IDENTIFY, "tool_classify", True),
            ("ai", "predictions", areas.PREDICTIONS, "upload_predictions", False),
            ("game", "play", areas.GAME_PLAY, "game_home", True),
            ("game", "statistics", areas.GAME_STATISTICS, "game_leaderboard", True),
            ("game", "unlocks", areas.GAME_UNLOCKS, "game_unlocks", True),
            ("game", "history", areas.GAME_HISTORY, "game_history", True),
            ("game", "settings", areas.GAME_ADMIN, "game_settings", False),
            ("account", "data", areas.MY_DATA, "data_management", True),
            ("account", "access_requests", areas.ACCESS_REQUESTS, "access_requests", False),
            ("account", "site_notice", areas.NOTICE, "site_notice", False),
        ]

        covered = {(sec, tab) for sec, tab, _, _, _ in tab_cases}
        all_controllable = {
            (section.key, tab.key)
            for section in site_sections.SECTIONS
            for tab in section.tabs
            if (section.key, tab.key) not in {("account", "account"), ("account", "access"), ("ai", "key")}
        }
        self.assertEqual(covered, all_controllable)

        for section_key, tab_key, switch_key, url_name, default_open in tab_cases:
            with self.subTest(tab=f"{section_key}:{tab_key}"):
                section = site_sections.BY_KEY[section_key]
                tab = next(t for t in section.tabs if t.key == tab_key)

                # Flip away from default
                flipped_state = TAKEN if default_open else GIVEN
                access_switches.set_person(self.target, {switch_key: flipped_state}, self.superuser, access_switches.ACCOUNT)
                user = self._fresh(self.target)
                self.assertEqual(site_sections.may_open(user, tab), not default_open)
                self.client.force_login(user)
                status = self.client.get(reverse(url_name)).status_code
                if default_open:
                    self.assertIn(status, (403, 404))
                else:
                    self.assertEqual(status, 200)

                # Reset back to default
                access_switches.set_person(self.target, {switch_key: EVERYONE}, self.superuser, access_switches.ACCOUNT)
                user = self._fresh(self.target)
                self.assertEqual(site_sections.may_open(user, tab), default_open)
                self.client.force_login(user)
                status = self.client.get(reverse(url_name)).status_code
                if default_open:
                    self.assertEqual(status, 200)
                else:
                    self.assertIn(status, (302, 403, 404))
