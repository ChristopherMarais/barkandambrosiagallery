"""Samples can be for one superuser alone at first (docs/access.md, "Samples for one superuser at first")."""
from importlib import import_module
from io import StringIO

from django.apps import apps
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import override_settings
from django.urls import reverse

from beetlesgallery.beetles_app import access_switches
from beetlesgallery.beetles_app.areas import NOBODY, SAMPLES_AREAS, SAMPLES_BROWSE, SAMPLES_FOR, SWITCHES, has_area, stored_defaults
from beetlesgallery.beetles_app.models import AccessChange, AccessDefault
from beetlesgallery.beetles_app.testing import PageBehaviourCase

from . import urls
from .testing import person

PAGE = reverse("access_switches")
first = import_module("beetlesgallery.lab.migrations.0004_for_one_superuser_at_first")


class ForOneSuperuserTests(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        self.owner, self.other = self.superuser, get_user_model().objects.create_superuser("other", password="pw")

    def choose(self, who, by):
        self.client.force_login(by)
        return self.client.post(PAGE, {"samples_for": who}, follow=True)

    def who_sees_samples(self):
        """The superusers who have the section: what the rule says, the page itself, and the menu. All the rest they have in any case."""
        found = []
        for user in (self.owner, self.other):
            self.assertTrue(all(has_area(self.fresh(user), switch.key) for switch in SWITCHES if switch.key not in SAMPLES_AREAS))
            self.client.force_login(user)
            answers = {all(has_area(self.fresh(user), key) for key in SAMPLES_AREAS), any(has_area(self.fresh(user), key) for key in SAMPLES_AREAS),
                       self.client.get(reverse("samples")).status_code == 200, 'href="/samples/"' in self.client.get(reverse("image_browser")).content.decode()}
            self.assertEqual(len(answers), 1, f"{user}: not the same everywhere")
            found += [user] * answers.pop()
        return found

    def fresh(self, user):
        return get_user_model().objects.get(pk=user.pk)

    def test_a_site_with_superusers_starts_without_it_and_a_new_site_with_it(self):
        self.assertEqual(self.who_sees_samples(), [self.owner, self.other])
        first.hide(apps, None)
        self.assertEqual(AccessDefault.objects.get(key=SAMPLES_FOR).level, NOBODY)
        self.assertEqual(self.who_sees_samples(), [])
        self.assertContains(self.client.get(PAGE), "none of them sees Samples yet.")
        first.show(apps, None)
        self.assertEqual(self.who_sees_samples(), [self.owner, self.other])
        get_user_model().objects.update(is_superuser=False)
        first.hide(apps, None)
        self.assertEqual(stored_defaults(), {})

    def test_the_first_time_does_not_undo_a_choice(self):
        self.choose("me", self.owner)
        first.hide(apps, None)
        self.assertEqual(self.who_sees_samples(), [self.owner])

    def test_only_me_and_then_everybody(self):
        first.hide(apps, None)
        self.assertContains(self.choose("me", self.owner), "only you see Samples.")
        self.assertEqual(self.who_sees_samples(), [self.owner])
        self.client.force_login(self.other)
        self.assertContains(self.client.get(PAGE), f"only {self.owner.username} sees Samples")
        self.assertContains(self.choose("me", self.other), "only you see Samples.")
        self.assertEqual(self.who_sees_samples(), [self.other])
        self.assertContains(self.choose("all", self.owner), "all of them see Samples")
        self.assertEqual(self.who_sees_samples(), [self.owner, self.other])
        log = access_switches.recent_changes()
        self.assertEqual([(line.by, line.switch_label, line.before_label, line.after_label) for line in log], [
            (self.owner, "Samples, for superusers", "One superuser", "All superusers"),
            (self.other, "Samples, for superusers", "One superuser", "One superuser"),
            (self.owner, "Samples, for superusers", "No superuser yet", "One superuser")])

    def test_what_is_so_already_or_makes_no_sense_changes_nothing(self):
        self.choose("me", self.owner)
        for who, says in (("me", "only you see Samples"), ("everybody", "Nothing was changed")):
            with self.subTest(who):
                self.assertContains(self.choose(who, self.owner), says)
                self.assertEqual((self.who_sees_samples(), AccessChange.objects.count()), ([self.owner], 1))

    def test_only_a_superuser_can_choose(self):
        self.choose("me", self.owner)
        self.choose("all", person("editor", SAMPLES_BROWSE))
        self.assertEqual(self.who_sees_samples(), [self.owner])

    def test_no_address_of_samples_answers_the_others(self):
        self.choose("me", self.owner)
        self.client.force_login(self.other)
        for one in urls.urlpatterns:
            address = reverse(one.name, kwargs=dict.fromkeys(one.pattern.converters, 1))
            for ask in (self.client.get, self.client.post):
                with self.subTest(address, how=ask.__name__):
                    self.assertEqual(ask(address).status_code, 403)

    def test_people_with_a_switch_have_it_in_any_case(self):
        reader = person("reader", SAMPLES_BROWSE)
        for choose in (lambda: first.hide(apps, None), lambda: self.choose("me", self.owner), lambda: self.choose("all", self.owner)):
            choose()
            self.client.force_login(reader)
            self.assertEqual(self.client.get(reverse("samples")).status_code, 200)

    def test_when_that_account_is_gone_nobody_has_it(self):
        self.choose("me", self.owner)
        get_user_model().objects.filter(pk=self.owner.pk).update(is_active=False)
        self.client.force_login(self.other)
        self.assertContains(self.client.get(PAGE), "none of them sees Samples yet")
        self.assertEqual(self.client.get(reverse("samples")).status_code, 403)

    def test_the_list_of_who_has_what_says_so(self):
        self.choose("me", self.owner)
        page = self.client.get(PAGE)
        self.assertContains(page, "Everything (superuser)", 1)
        self.assertContains(page, "Everything but Samples (superuser)", 1)
        lines = self.client.get(reverse("access_csv"), {"person": "other", "only": SAMPLES_BROWSE}).content.decode().splitlines()
        self.assertTrue(lines[1].endswith(",no,not for this superuser yet"), lines)

    @override_settings(STAGING=True)
    def test_on_staging_everybody_who_signs_in_sees_the_made_up_ones(self):
        """The account that everybody shares is a superuser, but not the one that Samples is for on the live site."""
        self.choose("me", self.owner)
        call_command("made_up_samples", stdout=StringIO())
        self.assertEqual(self.who_sees_samples(), [self.owner, self.other])
