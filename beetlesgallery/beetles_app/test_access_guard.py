"""
Access switch guard and rollout tests (P2-P5):
1. Guard test: every non-admin URL in beetlesgallery/urls.py MUST either carry an access switch (@area_required /
   @area_switch) or be explicitly listed in ALWAYS_OPEN, SUPERUSER_ONLY, or STAFF_ONLY. Every DRF API viewset/view
   must declare explicit permission_classes.
2. Behavioral tests: changing site defaults or taking away / granting the newly wired switches across Images, AI,
   Pathogens, Taxonomy, Game, and Account enforces access cleanly.
"""
import json

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase
from django.urls import URLResolver, get_resolver, reverse

from beetlesgallery.beetles_app import access_switches, areas
from beetlesgallery.beetles_app.access_switches import GIVEN, TAKEN
from beetlesgallery.beetles_app.areas import ACCOUNTS, TICKED
from beetlesgallery.beetles_app.models import AccessDefault, AreaGrant, KnowledgeFact, KnowledgeOpenGroup
from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_beetle, make_image, make_taxon

User = get_user_model()

# Routes intentionally open without an access switch (home, legal, auth, own account, public autocomplete, media)
ALWAYS_OPEN = {
    "image_browser",
    "team",
    "privacy",
    "accounts_root",
    "login",
    "logout",
    "signup",
    "request_access",
    "request_access_sent",
    "accounts/request-access/sent/",
    "create_account",
    "password_set",
    "verify_email",
    "password_reset",
    "password_reset_done",
    "my_account",
    "sign_out_devices",
    "described_names_for_species",
    "species_images",
    "taxonomy_search",
    "image_preview",
    "image_card_preview",
    "samples_scanned",
    "^media/(?P<path>.*)$",
}

# Superusers only by design (never a switch, so nobody can grant themselves more access)
SUPERUSER_ONLY = {
    "access_switches",
    "access_csv",
    "my_account_users",
    "scoped_assign_images",
    "scoped_revoke_images",
    "scoped_assign_taxon",
    "scoped_revoke_taxon",
    "scoped_taxon_search",
    "scoped_user_images",
    "ai_key",
    "ai_key_step",
    "ai_key_tree",
    "ai_key_rules",
    "ai_key_rule_save",
    "ai_key_rule_toggle",
    "ai_key_rule_delete",
    "ai_key_rules_restore_defaults",
    "ai_key_rules_audit",
    "samples_switch_day",
}

# Django staff-only views kept on @staff_member_required
STAFF_ONLY = {
    "game_player_report",
}


def _iter_urls(patterns=None, prefix=""):
    if patterns is None:
        patterns = get_resolver().url_patterns
    for pattern in patterns:
        route = prefix + str(pattern.pattern)
        if isinstance(pattern, URLResolver):
            if route.startswith("admin/"):
                continue
            yield from _iter_urls(pattern.url_patterns, route)
        else:
            if route.startswith("^static/"):
                continue
            yield getattr(pattern, "name", None) or route, route, pattern.callback


def _switch_of(callback):
    """Find _access_switch on a view function (unwrapping decorators if needed)."""
    seen = set()
    obj = callback
    while obj is not None and id(obj) not in seen:
        seen.add(id(obj))
        switch = getattr(obj, "_access_switch", None)
        if switch:
            return switch
        obj = getattr(obj, "__wrapped__", None)
    return None


class AccessGuardTests(SimpleTestCase):
    def test_every_url_has_a_switch_or_an_explicit_category(self):
        missing = []
        invalid_keys = []
        seen_names = set()
        for name, route, callback in _iter_urls():
            if route.startswith("api/"):
                cls = getattr(callback, "cls", None)
                self.assertIsNotNone(cls, f"API route '{name}' has no DRF view class")
                self.assertTrue(getattr(cls, "permission_classes", None),
                                f"API route '{name}' ({cls.__name__}) has no permission_classes")
                continue
            seen_names.add(name)
            switches = _switch_of(callback)
            if switches:
                for key in switches:
                    if key not in areas.BY_KEY:
                        invalid_keys.append((name, key))
                continue
            if name in ALWAYS_OPEN or name in SUPERUSER_ONLY or name in STAFF_ONLY:
                continue
            missing.append(f"{name} ({route})")

        self.assertEqual(invalid_keys, [], f"Unknown access switch keys: {invalid_keys}")
        self.assertEqual(missing, [],
                         "New URLs without an access switch or explicit ALWAYS_OPEN/SUPERUSER_ONLY entry:\n"
                         + "\n".join(missing))

        # Keep explicit lists tidy: no stale entries for removed URLs
        for label, group in (("ALWAYS_OPEN", ALWAYS_OPEN), ("SUPERUSER_ONLY", SUPERUSER_ONLY), ("STAFF_ONLY", STAFF_ONLY)):
            stale = sorted(group - seen_names)
            self.assertEqual(stale, [], f"Stale URLs in {label}: {stale}")


class RolloutBehaviourTests(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        self.basic = User.objects.create_user("rollout-basic", password="pw")

    def test_public_switches_can_be_restricted_to_accounts_or_taken_away(self):
        AccessDefault.objects.update_or_create(key=areas.BROWSE_IMAGES, defaults={"level": ACCOUNTS})
        self.assertRedirectsToLogin(self.client.get(reverse("beetles_image_browser")))
        self.client.force_login(self.basic)
        self.assertEqual(self.client.get(reverse("beetles_image_browser")).status_code, 200)
        access_switches.set_person(self.basic, {areas.BROWSE_IMAGES: TAKEN}, self.superuser, access_switches.ACCOUNT)
        self.assertEqual(self.client.get(reverse("beetles_image_browser")).status_code, 403)

    def test_flag_images_and_ai_switches(self):
        beetle = make_beetle(image=make_image(), bbox="unvalidated")
        self.client.force_login(self.basic)
        access_switches.set_person(self.basic, {areas.FLAG_IMAGES: TAKEN}, self.superuser, access_switches.ACCOUNT)
        res = self.client.post(reverse("report_roi", args=[beetle.id]), json.dumps({"reason": "bad_box"}),
                               content_type="application/json")
        self.assertEqual(res.status_code, 403)

        access_switches.set_person(self.basic, {areas.AI_IDENTIFY: TAKEN}, self.superuser, access_switches.ACCOUNT)
        self.assertEqual(self.client.get(reverse("tool_classify")).status_code, 403)
        self.assertEqual(self.client.post(reverse("tool_classify_warm")).status_code, 403)

        # Identification key is superuser-only (never a grantable switch, even with legacy AreaGrant)
        self.assertNotIn("ai_key", areas.BY_KEY)
        self.assertNotIn("ai_key", areas.requestable())
        AreaGrant.objects.create(user=self.basic, area="ai_key", allowed=True, granted_by=self.superuser)
        self.client.force_login(User.objects.get(pk=self.basic.pk))
        self.assertEqual(self.client.get(reverse("ai_key")).status_code, 403)
        self.assertEqual(self.client.post(reverse("ai_key_step"), "{}", content_type="application/json").status_code, 403)
        self.assertEqual(self.client.get(reverse("ai_key_tree")).status_code, 403)

        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(reverse("ai_key")).status_code, 403)
        self.assertEqual(self.client.post(reverse("ai_key_step"), "{}", content_type="application/json").status_code, 403)
        self.assertEqual(self.client.get(reverse("ai_key_tree")).status_code, 403)

        self.client.force_login(self.superuser)
        self.assertEqual(self.client.get(reverse("ai_key")).status_code, 200)
        self.assertEqual(self.client.post(reverse("ai_key_step"), "{}", content_type="application/json").status_code, 200)
        self.assertEqual(self.client.get(reverse("ai_key_tree")).status_code, 200)

    def test_pathogens_switches(self):
        AccessDefault.objects.update_or_create(key=areas.PATHOGENS_VIEW, defaults={"level": ACCOUNTS})
        self.assertRedirectsToLogin(self.client.get(reverse("interactions_preview")))
        self.client.force_login(self.basic)
        self.assertEqual(self.client.get(reverse("interactions_preview")).status_code, 200)
        access_switches.set_person(self.basic, {areas.PATHOGENS_DOWNLOAD: TAKEN}, self.superuser, access_switches.ACCOUNT)
        self.assertEqual(self.client.get(reverse("interactions_export")).status_code, 403)
        access_switches.set_person(self.basic, {areas.PATHOGENS_PROPOSALS: GIVEN}, self.superuser, access_switches.ACCOUNT)
        self.assertEqual(self.client.get(reverse("upload_interaction_proposals")).status_code, 200)

    def test_taxonomy_switches(self):
        taxon = make_taxon(valid_species_id="SW-1", scientific_name="Switchus testus", genus="Switchus")
        KnowledgeOpenGroup.objects.create(subject="genus:Switchus", opened_by=self.superuser)
        fact = KnowledgeFact.objects.create(fact_id="sw-1", subject="species:SW-1", section="hosts",
                                            predicate="has_host", label="Pinus", statement="Has host Pinus")
        self.client.force_login(self.basic)
        access_switches.set_person(self.basic, {areas.TAXONOMY_BROWSE: TAKEN}, self.superuser, access_switches.ACCOUNT)
        self.assertEqual(self.client.get(reverse("taxonomy_browser")).status_code, 403)
        self.assertEqual(self.client.get(reverse("species_page", args=[taxon.valid_species_id])).status_code, 403)

        access_switches.set_person(self.basic, {
            areas.TAXONOMY_BROWSE: GIVEN, areas.TAXONOMY_DOWNLOAD: TAKEN,
            areas.FACTS_VOTE: TAKEN, areas.FACTS_COMMENT: TAKEN,
        }, self.superuser, access_switches.ACCOUNT)
        self.assertEqual(self.client.get(reverse("species_csv", args=[taxon.valid_species_id])).status_code, 403)
        self.assertEqual(self.client.post(reverse("fact_vote", args=[fact.fact_id]), {"says": "agree"}).status_code, 403)
        self.assertEqual(self.client.post(reverse("fact_comment", args=[fact.fact_id]), {"text": "hi"}).status_code, 403)

    def test_game_and_account_switches(self):
        self.client.force_login(self.basic)
        access_switches.set_person(self.basic, {areas.GAME_PLAY: TAKEN, areas.GAME_FLAG: TAKEN}, self.superuser, access_switches.ACCOUNT)
        self.assertEqual(self.client.get(reverse("game_home")).status_code, 403)
        self.assertEqual(self.client.get(reverse("fact_game")).status_code, 403)
        self.assertEqual(self.client.post(reverse("fact_game_flag"), {}).status_code, 403)
        # Sibling Play tabs stay open until individually taken away
        self.assertEqual(self.client.get(reverse("game_leaderboard")).status_code, 200)
        self.assertEqual(self.client.get(reverse("game_unlocks")).status_code, 200)
        self.assertEqual(self.client.get(f"{reverse('game_expertise')}?panel=1").status_code, 200)
        self.assertEqual(self.client.get(reverse("game_history")).status_code, 200)

        access_switches.set_person(
            self.basic,
            {
                areas.GAME_STATISTICS: TAKEN,
                areas.GAME_UNLOCKS: TAKEN,
                areas.GAME_EXPERTISE: TAKEN,
                areas.GAME_HISTORY: TAKEN,
                areas.MY_DATA: TAKEN,
            },
            self.superuser,
            access_switches.ACCOUNT,
        )
        self.assertEqual(self.client.get(reverse("game_leaderboard")).status_code, 403)
        self.assertEqual(self.client.get(reverse("game_report")).status_code, 403)
        self.assertEqual(self.client.get(reverse("game_profile", args=[self.basic.id])).status_code, 403)
        self.assertEqual(self.client.get(reverse("game_unlocks")).status_code, 403)
        self.assertEqual(self.client.get(reverse("game_expertise")).status_code, 403)
        self.assertEqual(self.client.get(reverse("game_history")).status_code, 403)
        self.assertEqual(self.client.get(reverse("game_checked")).status_code, 403)
        self.assertEqual(self.client.get(reverse("game_taxa")).status_code, 403)
        self.assertEqual(self.client.get(reverse("data_management")).status_code, 403)
        self.assertEqual(self.client.get(reverse("stream_updates")).status_code, 403)

        access_switches.set_person(self.basic, {areas.GAME_ADMIN: GIVEN, areas.ACCESS_REQUESTS: GIVEN}, self.superuser, access_switches.ACCOUNT)
        self.assertEqual(self.client.get(reverse("game_settings")).status_code, 200)
        self.assertEqual(self.client.get(reverse("game_scoring")).status_code, 200)
        self.assertEqual(self.client.get(reverse("access_requests")).status_code, 200)
        self.assertIn('data-testid="tab-account-access_requests"', self.client.get(reverse("my_account")).content.decode())
        self.assertNotIn(areas.GAME_ADMIN, areas.requestable())
        self.assertNotIn(areas.ACCESS_REQUESTS, areas.requestable())
        self.assertNotIn(areas.PATHOGENS_PROPOSALS, areas.requestable())
        self.assertEqual(AccessDefault.objects.filter(level=TICKED).count(), 0)

