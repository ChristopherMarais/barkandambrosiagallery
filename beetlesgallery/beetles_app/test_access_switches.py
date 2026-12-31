"""
Access switches (areas.py, access_switches.py; owner, 14 Dec 2026): the rule, the list, the stored defaults and their
cache, the person's window on the Account page, access requests, and Django's admin. The Access tab has its own
file (test_access_tab.py) and so has the table of what every address answers (test_access_golden.py).
"""
import importlib
from unittest import mock

from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser, Permission
from django.core.cache import cache
from django.db import connection
from django.db.migrations.operations import AddField, CreateModel
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from beetlesgallery.beetles_app import access, access_switches, areas, site_sections
from beetlesgallery.beetles_app.access_switches import EVERYONE, GIVEN, TAKEN
from beetlesgallery.beetles_app.areas import ACCOUNTS, PUBLIC, READING, TICKED, VISITORS
from beetlesgallery.beetles_app.models import AccessChange, AccessDefault, AccessRequest, AreaGrant
from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_beetle, make_image

User = get_user_model()

MIGRATION = "0065_access_switches"   # renumber here too when it moves behind another migration

# What the site did before there were switches, written out: the code's defaults must stay this.
TICKED_TODAY = ["boxes", "annotate", "validate", "ai_recommend", "upload", "update", "bulk_validate", "coverage", "predictions",
                "species_tables", "interactions", "site_notice", "facts",
                "facts_hosts", "facts_fungi", "facts_organisms", "facts_places", "facts_size", "facts_traits", "facts_dna",
                "bulk_facts", "load_data", "samples_browse", "samples_private", "samples_download", "samples_edit", "samples_names", "samples_bulk", "samples_load",
                "samples_downloads",
                "game_admin", "access_requests", "pathogens_proposals"]
EVERY_ACCOUNT_TODAY = ["details", "download", "flag_images", "taxonomy_browse", "taxonomy_download",
                       "facts_vote", "facts_comment", "game_play", "game_flag",
                       "game_statistics", "game_unlocks", "game_expertise", "game_history",
                       "my_data", "pathogens_download"]
VISITORS_TODAY = ["browse_images", "ai_identify", "ai_keep_photo", "pathogens_view"]
REQUESTABLE_TODAY = ["boxes", "annotate", "validate", "ai_recommend", "upload", "update", "bulk_validate", "coverage", "bulk_facts",
                     "interactions", "facts",
                     "facts_hosts", "facts_fungi", "facts_organisms", "facts_places", "facts_size", "facts_traits", "facts_dna"]
SITE_TOOLS = ["site_notice", "species_tables", "predictions", "load_data",
              "samples_browse", "samples_private", "samples_download", "samples_edit", "samples_names", "samples_bulk", "samples_load", "samples_downloads", "game_admin", "access_requests", "pathogens_proposals"]


def fresh(user):
    """The account as a new request would load it (a user object remembers its switches and the defaults)."""
    return User.objects.get(pk=user.pk)


def has(user, key):
    return areas.has_area(fresh(user), key)


def default(key, level):
    """Store a default as Account -> Access does."""
    AccessDefault.objects.update_or_create(key=key, defaults={"level": level})


class SwitchCase(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        self.basic = User.objects.create_user("basic", password="pw")

    def edit(self, actor, target, **fields):
        """Save the person's window on the Account page."""
        self.client.force_login(actor)
        data = {"action_edit_user": "1", "user_id": target.id, "username": target.username,
                "role": "superuser" if target.is_superuser else "staff" if target.is_staff else "standard",
                "is_active": "on", **fields}
        return self.client.post(reverse("my_account"), data)

    def states(self, user):
        return access_switches.states_of(user)


class ListTests(SwitchCase):
    def test_the_codes_defaults_are_what_the_site_did_before(self):
        self.assertEqual(sorted(areas.KEYS), sorted(TICKED_TODAY))
        self.assertEqual(sorted(areas.BASIC_KEYS), sorted(EVERY_ACCOUNT_TODAY + VISITORS_TODAY))
        self.assertEqual(sorted(areas.ALL_KEYS), sorted(TICKED_TODAY + EVERY_ACCOUNT_TODAY + VISITORS_TODAY))
        self.assertEqual({s.key: s.default for s in areas.SWITCHES},
                         {**{key: TICKED for key in TICKED_TODAY},
                          **{key: ACCOUNTS for key in EVERY_ACCOUNT_TODAY},
                          **{key: VISITORS for key in VISITORS_TODAY}})
        self.assertEqual(areas.current_levels(), {s.key: s.default for s in areas.SWITCHES})   # nothing is stored

    def test_which_defaults_a_switch_may_take(self):
        for switch in areas.SWITCHES:
            with self.subTest(switch=switch.key):
                self.assertIn(switch.default, switch.levels)
                if switch.key in VISITORS_TODAY:
                    self.assertFalse(switch.site_tool)
                    self.assertEqual(switch.levels, PUBLIC)
                elif switch.key in SITE_TOOLS:
                    self.assertTrue(switch.site_tool)
                    self.assertEqual(switch.levels, (TICKED,))
                elif switch.key in EVERY_ACCOUNT_TODAY:
                    self.assertFalse(switch.site_tool)
                    self.assertEqual(switch.levels, READING)
                else:
                    self.assertFalse(switch.site_tool)
                    self.assertNotIn(VISITORS, switch.levels)
                    self.assertEqual(set(switch.levels), {TICKED, ACCOUNTS})

    def test_every_switch_has_a_place_that_the_sections_know(self):
        self.assertEqual(len(areas.ALL_KEYS), len(set(areas.ALL_KEYS)))
        for switch in areas.SWITCHES:
            with self.subTest(switch=switch.key):
                self.assertTrue(switch.label and switch.description)
                self.assertIn((switch.section, switch.tab), areas.TAB_LABELS)
                section = site_sections.BY_KEY.get(switch.section)
                if section is None:
                    self.assertIn(switch.section, ("pathogens", "site"))   # the two outside the sections
                    continue
                tab = next((tab for tab in section.tabs if tab.key == switch.tab), None)
                if tab is not None:   # a tab that is there has the same name in both lists
                    self.assertEqual(areas.TAB_LABELS[switch.section, switch.tab], tab.label)

    def test_the_lists_are_views_of_the_one_list(self):
        grouped = [a["key"] for group in areas.page_groups() for a in group["areas"]]
        self.assertEqual(grouped, areas.ALL_KEYS)
        self.assertEqual([key for _, items in areas.PAGES for key, _, _ in items], areas.ALL_KEYS)
        self.assertEqual([group["page"] for group in areas.page_groups()], [page for page, _ in areas.PAGES])
        self.assertEqual(areas.PAGES[0][0], "Images: Image browser")
        self.assertEqual(set(areas.LABELS), set(areas.ALL_KEYS))


class RuleTests(SwitchCase):
    """has_area, as a table: every default, every state of the person's own switch, every kind of visitor."""

    def test_the_rule(self):
        inactive = User.objects.create_user("inactive", password="pw", is_active=False)
        people = {"visitor": AnonymousUser(), "nobody": None, "basic": self.basic, "inactive": inactive,
                  "superuser": self.superuser}
        expected = {   # (level, the person's own switch): who has it
            (VISITORS, EVERYONE): {"visitor", "nobody", "basic", "inactive", "superuser"},
            (VISITORS, GIVEN): {"visitor", "nobody", "basic", "inactive", "superuser"},
            (VISITORS, TAKEN): {"visitor", "nobody", "inactive", "superuser"},   # taken from the account, so not "basic"
            (ACCOUNTS, EVERYONE): {"basic", "superuser"},
            (ACCOUNTS, GIVEN): {"basic", "superuser"},
            (ACCOUNTS, TAKEN): {"superuser"},
            (TICKED, EVERYONE): {"superuser"},
            (TICKED, GIVEN): {"basic", "superuser"},
            (TICKED, TAKEN): {"superuser"},
        }
        for (level, state), who_has in expected.items():
            AreaGrant.objects.all().delete()
            if state != EVERYONE:
                for user in (self.basic, inactive, self.superuser):
                    AreaGrant.objects.create(user=user, area="details", allowed=state == GIVEN)
            levels = {**{s.key: s.default for s in areas.SWITCHES}, "details": level}
            with mock.patch.object(areas, "stored_defaults", return_value={}), \
                    mock.patch.object(areas, "current_levels", return_value=levels):
                for name, person in people.items():
                    with self.subTest(level=level, state=state, who=name):
                        person = fresh(person) if getattr(person, "pk", None) else person
                        self.assertEqual(areas.has_area(person, "details"), name in who_has)

    def test_a_stored_default_decides_for_everybody_without_their_own_switch(self):
        self.assertTrue(has(self.basic, "details"))
        self.assertFalse(has(self.basic, "boxes"))
        default("details", TICKED)
        default("boxes", ACCOUNTS)
        self.assertFalse(has(self.basic, "details"))
        self.assertTrue(has(self.basic, "boxes"))
        self.assertFalse(areas.has_area(AnonymousUser(), "boxes"))   # "Every account" is never visitors
        self.assertTrue(has(self.superuser, "details"))

    def test_given_and_taken_away_beat_the_default(self):
        AreaGrant.objects.create(user=self.basic, area="details", allowed=False)
        AreaGrant.objects.create(user=self.basic, area="boxes", allowed=True)
        self.assertFalse(has(self.basic, "details"))
        self.assertTrue(has(self.basic, "boxes"))
        default("details", TICKED)
        default("boxes", ACCOUNTS)
        self.assertFalse(has(self.basic, "details"))
        self.assertTrue(has(self.basic, "boxes"))

    def test_a_given_switch_gives_the_ones_it_includes(self):
        AreaGrant.objects.create(user=self.basic, area="annotate")
        AreaGrant.objects.create(user=self.basic, area="bulk_validate")
        self.assertTrue(has(self.basic, "boxes"))
        self.assertTrue(has(self.basic, "validate"))
        self.assertFalse(has(self.basic, "ai_recommend"))

    def test_taking_the_included_switch_away_beats_the_one_that_includes_it(self):
        AreaGrant.objects.create(user=self.basic, area="annotate")
        AreaGrant.objects.create(user=self.basic, area="boxes", allowed=False)
        self.assertTrue(has(self.basic, "annotate"))
        self.assertFalse(has(self.basic, "boxes"))

    def test_a_switch_that_was_taken_away_gives_nothing_it_includes(self):
        AreaGrant.objects.create(user=self.basic, area="annotate", allowed=False)
        self.assertFalse(has(self.basic, "annotate"))
        self.assertFalse(has(self.basic, "boxes"))

    def test_only_a_given_switch_includes_another_not_an_open_default(self):
        default("annotate", ACCOUNTS)
        self.assertTrue(has(self.basic, "annotate"))
        self.assertFalse(has(self.basic, "boxes"))

    def test_a_key_that_is_not_in_the_list_is_only_for_people_it_was_given_to(self):
        self.assertFalse(has(self.basic, "something_new"))
        self.assertFalse(areas.has_area(AnonymousUser(), "something_new"))
        AreaGrant.objects.create(user=self.basic, area="something_new")
        self.assertTrue(has(self.basic, "something_new"))
        self.assertTrue(has(self.superuser, "something_new"))

    def test_a_stored_level_the_switch_may_not_take_is_ignored(self):
        default("site_notice", ACCOUNTS)   # a site-level tool: only people a superuser ticks
        default("boxes", VISITORS)         # changes data: never visitors
        default("details", "anything")
        self.assertFalse(has(self.basic, "site_notice"))
        self.assertFalse(has(self.basic, "boxes"))
        self.assertFalse(areas.has_area(AnonymousUser(), "boxes"))
        self.assertTrue(has(self.basic, "details"))
        self.assertEqual(areas.current_levels(), {s.key: s.default for s in areas.SWITCHES})

    def test_templates_get_every_switch(self):
        self.client.force_login(self.basic)
        shown = self.client.get(reverse("my_account")).context["areas"]
        self.assertEqual(set(shown), set(areas.ALL_KEYS))
        self.assertEqual({key for key, on in shown.items() if on}, set(EVERY_ACCOUNT_TODAY + VISITORS_TODAY))


class DefaultsCacheTests(SwitchCase):
    def test_the_defaults_are_read_once_and_then_come_from_the_cache(self):
        default("details", TICKED)
        with self.assertNumQueries(1):
            self.assertEqual(areas.stored_defaults(), {"details": TICKED})
        with self.assertNumQueries(0):
            self.assertEqual(areas.stored_defaults(), {"details": TICKED})
            self.assertEqual(areas.current_levels()["details"], TICKED)

    def test_no_stored_default_is_remembered_too(self):
        with self.assertNumQueries(1):
            self.assertEqual(areas.stored_defaults(), {})
        with self.assertNumQueries(0):
            self.assertEqual(areas.stored_defaults(), {})

    def test_one_request_asks_once_however_many_switches_it_checks(self):
        user = fresh(self.basic)
        with mock.patch.object(areas, "stored_defaults", wraps=areas.stored_defaults) as read:
            for key in areas.ALL_KEYS:
                areas.has_area(user, key)
        self.assertEqual(read.call_count, 1)

    def test_changing_a_default_clears_the_cache(self):
        self.assertTrue(has(self.basic, "details"))                    # the cache now holds "nothing stored"
        access_switches.set_default("details", TICKED, self.superuser)
        self.assertFalse(has(self.basic, "details"))
        access_switches.set_default("details", ACCOUNTS, self.superuser)
        self.assertTrue(has(self.basic, "details"))

    def test_any_write_to_the_table_clears_the_cache(self):
        self.assertEqual(areas.stored_defaults(), {})
        row = AccessDefault.objects.create(key="download", level=TICKED)    # e.g. from a shell
        self.assertEqual(areas.stored_defaults(), {"download": TICKED})
        row.delete()
        self.assertEqual(areas.stored_defaults(), {})

    def test_without_the_cache_the_table_is_read(self):
        default("details", TICKED)
        with mock.patch.object(cache, "get", side_effect=RuntimeError("no cache")), \
                mock.patch.object(cache, "set", side_effect=RuntimeError("no cache")), \
                self.assertLogs("beetlesgallery.beetles_app.areas", level="ERROR"):
            self.assertEqual(areas.stored_defaults(), {"details": TICKED})
            self.assertFalse(has(self.basic, "details"))

    def test_without_the_table_the_codes_defaults_are_used_and_it_is_logged(self):
        default("details", TICKED)
        cache.clear()
        with mock.patch.object(AccessDefault.objects, "values_list", side_effect=RuntimeError("no table")), \
                self.assertLogs("beetlesgallery.beetles_app.areas", level="ERROR") as logged:
            self.assertEqual(areas.stored_defaults(), {})
            self.assertTrue(has(self.basic, "details"))       # the code's default: every account
            self.assertFalse(has(self.basic, "boxes"))
        self.assertIn("using the code's defaults", logged.output[0])
        self.assertEqual(areas.stored_defaults(), {"details": TICKED})   # the failure was not remembered


class MigrationTests(TestCase):
    """The migration keeps every grant there was as "given", and stores no default."""

    def test_every_grant_of_before_is_given_after(self):
        migration = importlib.import_module(f"beetlesgallery.beetles_app.migrations.{MIGRATION}").Migration
        # It adds one column and two empty tables, and moves no data
        self.assertEqual([type(op) for op in migration.operations], [AddField, CreateModel, CreateModel])
        added = migration.operations[0]
        self.assertEqual((added.model_name, added.name, added.field.default), ("areagrant", "allowed", True))
        column = AreaGrant._meta.get_field("allowed")
        self.assertEqual(added.field.deconstruct()[1:], column.deconstruct()[1:])

        # The table as it was before (no such column), with grants as they were written then; then the column is
        # added the way the migration adds it.
        person = User.objects.create_user("before", password="pw")
        keys = TICKED_TODAY + EVERY_ACCOUNT_TODAY
        with connection.cursor() as cursor:
            cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")   # so the table can be altered inside the test's transaction
            with connection.schema_editor() as editor:
                editor.remove_field(AreaGrant, column)
            cursor.executemany("INSERT INTO area_grant (user_id, area, created_at) VALUES (%s, %s, now())",
                               [(person.id, key) for key in keys])
            cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
            with connection.schema_editor() as editor:
                editor.add_field(AreaGrant, column)
        grants = AreaGrant.objects.filter(user=person)
        self.assertEqual(sorted(grants.values_list("area", flat=True)), sorted(keys))
        self.assertTrue(all(grants.values_list("allowed", flat=True)))
        self.assertFalse(AccessDefault.objects.exists())
        self.assertFalse(AccessChange.objects.exists())
        cache.clear()
        for key in keys:
            self.assertTrue(areas.has_area(User.objects.get(pk=person.id), key), key)


class PersonWindowTests(SwitchCase):
    def page(self):
        self.client.force_login(self.superuser)
        return self.client.get(reverse("my_account")).content.decode()

    def test_a_switch_every_account_has_is_a_choice_of_three_and_the_others_are_ticks(self):
        page = self.page()
        for key in EVERY_ACCOUNT_TODAY + VISITORS_TODAY:
            self.assertIn(f'name="switch_{key}"', page)
            self.assertNotIn(f'name="areas" value="{key}"', page)
        for key in TICKED_TODAY:
            self.assertIn(f'name="areas" value="{key}"', page)
            self.assertNotIn(f'name="switch_{key}"', page)
        self.assertIn("As everyone: on (every account)", page)
        self.assertEqual(page.count('data-testid="permission-page"'), len(areas.PAGES))
        self.assertIn('data-testid="superuser-has-everything"', page)

    def test_the_form_follows_a_changed_default(self):
        default("boxes", ACCOUNTS)
        default("details", TICKED)
        page = self.page()
        self.assertIn('name="switch_boxes"', page)
        self.assertIn('name="areas" value="details"', page)

    def test_what_was_given_and_taken_away_is_passed_to_the_window(self):
        AreaGrant.objects.create(user=self.basic, area="upload")
        AreaGrant.objects.create(user=self.basic, area="download", allowed=False)
        page = self.page()
        self.assertIn("'upload',", page)
        self.assertIn("'download'\n", page.replace("\r\n", "\n"))
        self.assertIn('data-testid="less-access"', page)

    def test_give_and_take_away_and_back(self):
        self.edit(self.superuser, self.basic, areas=["boxes"], switch_details="taken", switch_download="given")
        self.assertEqual(self.states(self.basic), {"boxes": GIVEN, "details": TAKEN, "download": GIVEN})
        self.assertEqual(AreaGrant.objects.get(user=self.basic, area="details").granted_by, self.superuser)
        self.assertTrue(has(self.basic, "boxes"))
        self.assertFalse(has(self.basic, "details"))
        self.edit(self.superuser, self.basic, switch_details="everyone", switch_download="everyone")
        self.assertEqual(self.states(self.basic), {})
        self.assertFalse(has(self.basic, "boxes"))
        self.assertTrue(has(self.basic, "details"))

    def test_only_the_differences_are_written_and_each_is_logged(self):
        self.edit(self.superuser, self.basic, areas=["boxes", "upload"], switch_details="taken", switch_download="everyone")
        first = {row.switch: row for row in AccessChange.objects.all()}
        self.assertEqual(set(first), {"boxes", "upload", "details"})
        row = first["details"]
        self.assertEqual((row.by, row.by_name, row.person, row.person_name, row.whole_site, row.before, row.after, row.via),
                         (self.superuser, "super", self.basic, "basic", False, EVERYONE, TAKEN, access_switches.ACCOUNT))
        created = dict(AreaGrant.objects.filter(user=self.basic).values_list("area", "created_at"))
        self.edit(self.superuser, self.basic, areas=["boxes"], switch_details="taken", switch_download="everyone")
        self.assertEqual(AccessChange.objects.count(), 4)     # only upload changed
        last = AccessChange.objects.order_by("-id").first()
        self.assertEqual((last.switch, last.before, last.after), ("upload", GIVEN, EVERYONE))
        self.assertEqual(dict(AreaGrant.objects.filter(user=self.basic).values_list("area", "created_at")),
                         {key: when for key, when in created.items() if key != "upload"})

    def test_an_unticked_box_leaves_a_switch_that_was_taken_away(self):
        AreaGrant.objects.create(user=self.basic, area="boxes", allowed=False)   # taken while it was open to all
        self.edit(self.superuser, self.basic)
        self.assertEqual(self.states(self.basic), {"boxes": TAKEN})
        self.assertFalse(AccessChange.objects.exists())
        self.edit(self.superuser, self.basic, areas=["boxes"])
        self.assertEqual(self.states(self.basic), {"boxes": GIVEN})

    def test_unknown_switches_and_choices_are_ignored(self):
        self.edit(self.superuser, self.basic, areas=["superuser", "nothing"], switch_details="maybe", switch_nothing="given")
        self.assertEqual(self.states(self.basic), {})
        self.assertFalse(AccessChange.objects.exists())

    def test_only_a_superuser_changes_switches(self):
        AreaGrant.objects.create(user=self.basic, area="upload")
        for actor in (self.basic, self.staff):
            with self.subTest(actor=actor.username):
                for target in (actor, self.basic):   # not for themselves, not for anybody else
                    self.edit(actor, target, areas=["boxes", "site_notice"], switch_details="taken", role="standard")
                self.assertEqual(self.states(self.basic), {"upload": GIVEN})
                self.assertFalse(has(actor, "site_notice"))
        self.assertFalse(AccessChange.objects.exists())
        self.client.logout()
        self.client.post(reverse("my_account"), {"action_edit_user": "1", "user_id": self.basic.id, "username": "basic",
                                                 "role": "standard", "is_active": "on", "areas": ["boxes"]})
        self.assertEqual(self.states(self.basic), {"upload": GIVEN})

    def test_a_superusers_access_cannot_be_changed_here(self):
        other = User.objects.create_superuser("other-super", password="pw")
        AreaGrant.objects.create(user=other, area="upload")
        self.edit(self.superuser, other, areas=["boxes"], switch_details="taken")
        self.assertEqual(self.states(other), {"upload": GIVEN})
        self.assertTrue(has(other, "details"))
        self.assertFalse(AccessChange.objects.exists())
        self.assertEqual(access_switches.set_person(other, {"details": TAKEN}, self.superuser, access_switches.ACCOUNT), [])

    def test_someone_made_a_superuser_keeps_their_rows_and_someone_made_standard_gets_the_form(self):
        self.edit(self.superuser, self.basic, role="superuser", switch_details="taken")
        self.assertEqual(self.states(self.basic), {})
        self.assertTrue(fresh(self.basic).is_superuser)
        self.edit(self.superuser, self.basic, role="standard", switch_details="taken", areas=["boxes"])
        self.assertEqual(self.states(self.basic), {"details": TAKEN, "boxes": GIVEN})

    def test_the_staff_preset_still_ticks_the_curator_set(self):
        page = self.page()
        self.assertIn('const CURATOR_AREAS = ["boxes", "annotate", "validate", "ai_recommend", "upload", "update", "interactions"];', page)


class TakenAwayEverywhereTests(SwitchCase):
    """A switch taken from a person is gone on every path that checks it: the page, the API, the templates."""

    def test_a_page_and_its_links(self):
        cache.clear()
        beetle = make_beetle(image=make_image())
        self.client.force_login(self.basic)
        link = f'href="{reverse("beetle_detail", args=[beetle.id])}"'
        self.assertEqual(self.client.get(reverse("beetle_detail", args=[beetle.id])).status_code, 200)
        self.assertIn(
            link,
            self.client.get(reverse("beetles_image_browser"), HTTP_X_REQUESTED_WITH="XMLHttpRequest").content.decode(),
        )
        access_switches.set_person(self.basic, {"details": TAKEN, "download": TAKEN}, self.superuser, access_switches.ACCOUNT)
        cache.clear()
        response = self.client.get(reverse("beetle_detail", args=[beetle.id]))
        self.assertContains(response, 'data-testid="needs-access"', status_code=403)
        self.assertNotIn(
            link,
            self.client.get(reverse("beetles_image_browser"), HTTP_X_REQUESTED_WITH="XMLHttpRequest").content.decode(),
        )
        self.assertEqual(self.client.post(reverse("start_batch_download"), {"selection_mode": "ids"}).status_code, 403)

    def test_the_api_and_the_annotation_page(self):
        beetle = make_beetle(bbox="unvalidated")
        self.client.force_login(self.staff)   # a curator: boxes, names, validation
        self.assertEqual(self.client.get(reverse("tool_annotate")).status_code, 200)
        self.assertEqual(self.client.get("/api/v1/beetles/").status_code, 200)
        access_switches.set_person(self.staff, {"validate": TAKEN}, self.superuser, access_switches.ACCOUNT)
        self.assertEqual(self.client.post(f"/api/v1/beetles/{beetle.id}/validate/").status_code, 403)
        self.assertIn("const CAN_VALIDATE = false;", self.client.get(reverse("tool_annotate")).content.decode())
        access_switches.set_person(self.staff, {"boxes": TAKEN}, self.superuser, access_switches.ACCOUNT)
        self.assertEqual(self.client.get("/api/v1/beetles/").status_code, 403)   # though "annotate" includes boxes
        self.assertEqual(self.client.get(reverse("tool_annotate")).status_code, 403)
        self.assertNotIn('data-testid="tab-images-annotate"', self.client.get(reverse("beetles_image_browser")).content.decode())

    def test_an_opened_switch_opens_its_page_to_every_account_but_not_to_visitors(self):
        default("bulk_validate", ACCOUNTS)
        self.assertEqual(self.client.get(reverse("bulk_validate")).status_code, 302)
        self.client.force_login(self.basic)
        self.assertEqual(self.client.get(reverse("bulk_validate")).status_code, 200)
        self.assertIn('data-testid="tab-images-bulk_validate"', self.client.get(reverse("beetles_image_browser")).content.decode())
        access_switches.set_person(self.basic, {"bulk_validate": TAKEN}, self.superuser, access_switches.ACCOUNT)
        self.assertEqual(self.client.get(reverse("bulk_validate")).status_code, 403)


class AccessRequestTests(SwitchCase):
    def waiting(self, user):
        return AccessRequest.objects.create(name="Ada", email="ada@example.org", user=user, email_verified_at=timezone.now())

    def decide(self, request, *keys):
        return access.decide(request.id, "grant", self.superuser, "", lambda path: f"http://testserver{path}", areas=list(keys))

    def test_with_the_codes_defaults_a_request_can_give_what_it_could_before(self):
        self.assertEqual(sorted(areas.requestable()), sorted(REQUESTABLE_TODAY))
        self.assertEqual(areas.requestable(), areas.REQUESTABLE)
        self.assertFalse(set(SITE_TOOLS) & set(areas.requestable()))
        self.assertEqual([g["group"] for g in areas.grouped_areas()], ["Viewing", "Editing"])   # viewing: Coverage
        self.assertEqual(sorted(a["key"] for g in areas.grouped_areas() for a in g["areas"]), sorted(REQUESTABLE_TODAY))

    def test_what_can_be_asked_for_follows_the_defaults(self):
        default("details", TICKED)   # now given one by one: it can be asked for
        default("boxes", ACCOUNTS)   # now in every account: nothing to ask for
        self.assertIn("details", areas.requestable())
        self.assertNotIn("boxes", areas.requestable())
        self.assertEqual([g["group"] for g in areas.grouped_areas()], ["Viewing", "Editing"])
        self.client.force_login(self.superuser)
        self.waiting(self.basic)
        page = self.client.get(reverse("access_requests")).content.decode()
        self.assertIn('value="details"', page)
        self.assertNotIn('value="boxes"', page)

    def test_approving_gives_and_logs_and_never_a_site_tool(self):
        decision = self.decide(self.waiting(self.basic), "upload", "site_notice", "details", "nothing")
        self.assertEqual(decision.granted, ["upload"])
        self.assertEqual(self.states(self.basic), {"upload": GIVEN})
        row = AccessChange.objects.get()
        self.assertEqual((row.switch, row.before, row.after, row.via, row.person, row.by),
                         ("upload", EVERYONE, GIVEN, access_switches.REQUEST, self.basic, self.superuser))

    def test_approving_gives_back_what_was_taken_away_and_keeps_the_rest(self):
        AreaGrant.objects.create(user=self.basic, area="upload", allowed=False)
        AreaGrant.objects.create(user=self.basic, area="boxes")
        AreaGrant.objects.create(user=self.basic, area="download", allowed=False)
        self.decide(self.waiting(self.basic), "upload", "boxes")
        self.assertEqual(self.states(self.basic), {"upload": GIVEN, "boxes": GIVEN, "download": TAKEN})
        self.assertEqual([(c.switch, c.before, c.after) for c in AccessChange.objects.all()], [("upload", TAKEN, GIVEN)])


class AdminTests(SwitchCase):
    def test_no_permission_of_djangos_own_opens_access_in_the_admin(self):
        self.staff.user_permissions.add(*Permission.objects.filter(
            content_type__app_label="beetles_app", content_type__model__in=["areagrant", "accessdefault", "accesschange"]))
        self.client.force_login(fresh(self.staff))
        for model in ("areagrant", "accessdefault", "accesschange"):
            with self.subTest(model=model):
                self.assertEqual(self.client.get(f"/admin/beetles_app/{model}/").status_code, 403)
        before = AreaGrant.objects.count()
        self.client.post("/admin/beetles_app/areagrant/add/", {"user": self.staff.id, "area": "site_notice", "allowed": "on"})
        self.assertEqual(AreaGrant.objects.count(), before)

    def test_a_superusers_change_in_the_admin_is_logged_and_defaults_are_read_only_there(self):
        self.client.force_login(self.superuser)
        self.client.post("/admin/beetles_app/areagrant/add/", {"user": self.basic.id, "area": "upload", "allowed": "on"})
        self.assertEqual(self.states(self.basic), {"upload": GIVEN})
        row = AccessChange.objects.get()
        self.assertEqual((row.switch, row.before, row.after, row.via, row.person_name), ("upload", EVERYONE, GIVEN, "admin", "basic"))
        grant = AreaGrant.objects.get(user=self.basic, area="upload")
        self.client.post(f"/admin/beetles_app/areagrant/{grant.id}/delete/", {"post": "yes"})
        self.assertEqual(self.states(self.basic), {})
        self.assertEqual(AccessChange.objects.count(), 2)
        self.assertEqual(self.client.get("/admin/beetles_app/accessdefault/").status_code, 200)
        self.assertEqual(self.client.get("/admin/beetles_app/accessdefault/add/").status_code, 403)
        self.assertEqual(self.client.get("/admin/beetles_app/accesschange/add/").status_code, 403)


class SectionsTests(SwitchCase):
    def test_the_access_tab_is_for_superusers(self):
        tab = next(tab for tab in site_sections.BY_KEY["account"].tabs if tab.key == "access")
        self.assertEqual((tab.url_name, tab.access), ("access_switches", site_sections.SUPERUSER))
        self.assertTrue(site_sections.may_open(self.superuser, tab))
        for user in (self.basic, self.staff, AnonymousUser(), None):
            self.assertFalse(site_sections.may_open(user, tab))
        self.assertEqual(site_sections.find("/tools/access/")[1].key, "access")
        self.assertEqual(site_sections.find("/tools/access-requests/")[1].key, "access_requests")

    def test_the_ai_key_tab_is_for_superusers_and_not_a_switch(self):
        tab = next(tab for tab in site_sections.BY_KEY["ai"].tabs if tab.key == "key")
        self.assertEqual((tab.url_name, tab.access), ("ai_key", site_sections.SUPERUSER))
        self.assertNotIn("ai_key", areas.BY_KEY)
        self.assertTrue(site_sections.may_open(self.superuser, tab))
        for user in (self.basic, self.staff, AnonymousUser(), None):
            self.assertFalse(site_sections.may_open(user, tab))
        self.assertEqual(site_sections.find("/tools/key/")[1].key, "key")

    def test_a_tab_on_a_switch_asks_has_area_for_visitors_too(self):
        tab = next(tab for tab in site_sections.BY_KEY["images"].tabs if tab.key == "annotate")
        self.assertFalse(site_sections.may_open(AnonymousUser(), tab))
        with mock.patch.object(site_sections, "has_area", return_value=True) as asked:
            self.assertTrue(site_sections.may_open(AnonymousUser(), tab))
        asked.assert_called()
