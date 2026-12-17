"""
Regression tests for PR A (navigation, tab IA cleanup, dynamic titles, auth copy, safe page_tabs.js,
taxonomy facts gating, account/access requests polish, and stale copy fixes).
"""
from pathlib import Path

from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.test import SimpleTestCase
from django.urls import reverse
from django.utils import timezone

from beetlesgallery.beetles_app import access_switches, areas, site_sections
from beetlesgallery.beetles_app.access_switches import GIVEN, TAKEN
from beetlesgallery.beetles_app.models import (
    AccessRequest, KnowledgeComment, KnowledgeFact, KnowledgeOpenGroup, KnowledgeUpload,
)
from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_taxon

User = get_user_model()
TEMPLATES = Path(__file__).resolve().parent.parent / "templates"


class TabTitleAndSmartRoutingTests(PageBehaviourCase):
    def test_cleaned_tab_labels_and_history_rounds_prefix(self):
        labels = {
            section.key: [tab.label for tab in section.tabs]
            for section in site_sections.SECTIONS
        }
        self.assertEqual(labels["images"], ["Image browser", "Annotate", "Multi-validate", "Data"])
        self.assertEqual(labels["taxonomy"], ["Taxonomy browser", "Edit", "Data"])
        self.assertEqual(labels["ai"], ["Identify", "Key", "Data"])
        self.assertEqual(labels["game"], ["Play", "Statistics", "Unlocks", "Expertise", "History", "Settings"])
        self.assertEqual(labels["account"], ["Profile", "My data", "Requests", "Permissions", "Notice"])

        section, tab = site_sections.find("/game/rounds/00000000-0000-0000-0000-000000000001/")
        self.assertEqual((section.key, tab.key), ("game", "history"))

    def test_smart_section_routing_and_hiding_when_no_tabs_permitted(self):
        restricted = User.objects.create_user("restricted", password="pw")
        access_switches.set_person(
            restricted,
            {
                areas.BROWSE_IMAGES: TAKEN,
                areas.BOXES: GIVEN,
                areas.AI_IDENTIFY: TAKEN,
                areas.PREDICTIONS: GIVEN,
                areas.GAME_PLAY: TAKEN,
                areas.GAME_STATISTICS: TAKEN,
                areas.GAME_UNLOCKS: TAKEN,
                areas.GAME_EXPERTISE: TAKEN,
                areas.GAME_HISTORY: TAKEN,
                areas.TAXONOMY_BROWSE: TAKEN,
            },
            self.superuser,
            access_switches.ACCOUNT,
        )
        restricted = User.objects.get(pk=restricted.pk)

        # Images and AI route directly to first permitted secondary tab
        self.assertEqual(site_sections.section_url(site_sections.BY_KEY["images"], restricted), reverse("tool_annotate"))
        self.assertEqual(site_sections.section_url(site_sections.BY_KEY["ai"], restricted), reverse("upload_predictions"))
        # Backwards-compatible section.url_name stays on tabs[0]
        self.assertEqual(site_sections.BY_KEY["images"].url_name, "beetles_image_browser")

        # Sections with 0 permitted tabs are hidden for signed-in users
        visible_keys = [s.key for s in site_sections.menu_sections(restricted)]
        self.assertEqual(visible_keys, ["images", "ai"])

        # Signed-out visitors still see all 4 main menu sections
        self.assertEqual(
            [s.key for s in site_sections.menu_sections(AnonymousUser())],
            ["images", "taxonomy", "ai", "game"],
        )

        # Rendered home/nav links reflect smart routing and hidden sections
        self.client.force_login(restricted)
        home = self.client.get(reverse("image_browser")).content.decode()
        self.assertIn(f'href="{reverse("tool_annotate")}"', home)
        self.assertIn(f'href="{reverse("upload_predictions")}"', home)
        self.assertNotIn('data-testid="home-section-game"', home)
        self.assertNotIn('data-testid="home-section-taxonomy"', home)


class BaseTitleAuthCopyAndIconsTests(PageBehaviourCase):
    def test_dynamic_page_titles_render_child_blocks(self):
        team_html = self.client.get(reverse("team")).content.decode()
        self.assertIn("<title>Our team and partners | Bark & Ambrosia Beetle Gallery</title>", team_html)

        privacy_html = self.client.get(reverse("privacy")).content.decode()
        self.assertIn("<title>Privacy notice | Bark & Ambrosia Beetle Gallery</title>", privacy_html)

        signin_html = self.client.get(reverse("login")).content.decode()
        self.assertIn("<title>Sign in | Bark & Ambrosia Beetle Gallery</title>", signin_html)
        self.assertIn('<h1 class="page-title">Sign in</h1>', signin_html)
        for stale in ("text-title-md2", "border-stroke", "shadow-default", "dark:bg-boxdark"):
            self.assertNotIn(stale, signin_html)

    def test_auth_copy_is_standardized_to_sign_in_and_sign_out(self):
        anon_html = self.client.get(reverse("beetles_image_browser")).content.decode()
        self.assertNotIn(">Login<", anon_html)
        self.assertNotIn("Sign In", anon_html)
        self.assertGreaterEqual(anon_html.count("Sign in"), 2)

        self.client.force_login(self.user)
        authed_html = self.client.get(reverse("beetles_image_browser")).content.decode()
        self.assertNotIn(">Logout<", authed_html)
        self.assertGreaterEqual(authed_html.count("Sign out"), 2)

    def test_uicons_brands_removed_and_team_uses_inline_svgs(self):
        base = (TEMPLATES / "base.html").read_text(encoding="utf-8")
        self.assertNotIn("uicons-brands", base)
        for path in TEMPLATES.rglob("*.html"):
            self.assertNotIn("fi-brands-", path.read_text(encoding="utf-8"), path.name)

        team_html = self.client.get(reverse("team")).content.decode()
        self.assertIn("<svg ", team_html)
        self.assertNotIn("fi-brands-", team_html)


class TaxonomyFactsGatingAndAnchorsTests(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        self.taxon = make_taxon(valid_species_id="P-1", scientific_name="Politus unus", genus="Politus",
                                tribe="Politini", subfamily="Scolytinae")
        KnowledgeOpenGroup.objects.create(subject="genus:Politus", opened_by=self.superuser)
        self.fact = KnowledgeFact.objects.create(
            fact_id="p-f1", subject="species:P-1", section="hosts",
            predicate="has_host", label="Pinus", statement="Has host Pinus", in_release=True,
        )

    def test_vote_and_comment_controls_are_gated_on_switches(self):
        self.client.force_login(self.user)
        access_switches.set_person(
            self.user,
            {areas.FACTS_VOTE: TAKEN, areas.FACTS_COMMENT: TAKEN},
            self.superuser,
            access_switches.ACCOUNT,
        )
        card = self.client.get(reverse("fact_card", args=[self.fact.fact_id]))
        self.assertNotContains(card, 'data-testid="vote"')
        self.assertNotContains(card, 'class="kg-comment-form"')

    def test_facts_editor_can_hide_comment_even_without_facts_comment_switch(self):
        comment = KnowledgeComment.objects.create(fact=self.fact, user=self.user, text="Spam comment")
        editor = User.objects.create_user("fact-editor", password="pw")
        access_switches.set_person(
            editor,
            {areas.FACTS: GIVEN, areas.FACTS_COMMENT: TAKEN},
            self.superuser,
            access_switches.ACCOUNT,
        )
        self.client.force_login(editor)
        res = self.client.post(reverse("comment_hide", args=[comment.pk]), {"reason": "Off-topic"})
        self.assertEqual(res.status_code, 200)
        comment.refresh_from_db()
        self.assertIsNotNone(comment.hidden_at)
        self.assertEqual(comment.hidden_reason, "Off-topic")

    def test_fact_changes_and_upload_have_changes_anchor(self):
        self.client.force_login(self.superuser)
        upload = KnowledgeUpload.objects.create(user=self.superuser, filename="batch.csv")
        upload_html = self.client.get(reverse("facts_upload", args=[upload.pk])).content.decode()
        self.assertIn('id="changes"', upload_html)
        changes_tpl = (TEMPLATES / "beetles" / "fact_changes.html").read_text(encoding="utf-8")
        self.assertEqual(changes_tpl.count('id="changes"'), 2)


class AccountAccessRequestsAndCopyTests(PageBehaviourCase):
    def test_accounts_root_redirects_to_my_account(self):
        res = self.client.get("/accounts/")
        self.assertRedirects(res, reverse("my_account"), fetch_redirect_response=False)

    def test_needs_access_hides_request_cta_for_site_tools(self):
        self.client.force_login(self.user)
        # Site tool: should NOT invite "Ask for more access"
        res_tool = self.client.get(reverse("site_notice"))
        self.assertContains(res_tool, 'data-testid="needs-access"', status_code=403)
        self.assertNotContains(res_tool, "Ask for more access", status_code=403)

        # Requestable area: SHOULD invite "Ask for more access"
        res_req = self.client.get(reverse("bulk_validate"))
        self.assertContains(res_req, 'data-testid="needs-access"', status_code=403)
        self.assertContains(res_req, "Ask for more access", status_code=403)

    def test_access_requests_history_shows_human_labels_and_keeps_global_areas_dict(self):
        AccessRequest.objects.create(
            name="Grace Hopper", email="grace@example.org", user=self.user,
            status=AccessRequest.Status.APPROVED, granted_role="areas",
            granted_areas=["bulk_validate", "upload"],
            decided_by=self.superuser, decided_at=timezone.now(),
        )
        self.client.force_login(self.superuser)
        res = self.client.get(reverse("access_requests"))
        self.assertEqual(res.status_code, 200)
        # Global areas dict from context processor is not shadowed
        self.assertIsInstance(res.context["areas"], dict)
        self.assertIn("area_list", res.context)
        html = res.content.decode()
        self.assertIn("Granted Bulk validate, Upload new images", html)
        self.assertNotIn("Granted bulk_validate", html)

    def test_my_account_edit_modal_labels_and_superuser_gating(self):
        self.client.force_login(self.superuser)
        su_html = self.client.get(reverse("my_account")).content.decode()
        self.assertIn('id="modal-edit-user"', su_html)
        for target_id in ("edit-is-active", "edit-username", "edit-role", "edit-new-password"):
            self.assertIn(f'for="{target_id}"', su_html)

        self.client.force_login(self.user)
        basic_html = self.client.get(reverse("my_account")).content.decode()
        self.assertNotIn('id="modal-edit-user"', basic_html)
        self.assertIn('data-testid="ask-more-access"', basic_html)

    def test_landing_privacy_and_site_notice_copy_fixes(self):
        home = self.client.get(reverse("image_browser")).content.decode()
        for alt in ('alt="NSF"', 'alt="USDA APHIS"', 'alt="USDA Forest Service"', 'alt="Florida Forest Service"'):
            self.assertIn(alt, home)
        self.assertNotIn('alt="USDA"', home)

        privacy = self.client.get(reverse("privacy")).content.decode()
        self.assertIn('"How it works" on the game page', privacy)
        self.assertNotIn('"How to play" on the game page', privacy)

        self.client.force_login(self.superuser)
        notice = self.client.get(reverse("site_notice")).content.decode()
        self.assertIn("Visitors see it within a minute.", notice)
        self.assertNotIn("Players see it within a minute.", notice)


class StaticTemplateGuardsTests(SimpleTestCase):
    def test_no_back_links_in_taxonomy_data_modals_or_fallbacks(self):
        for rel in ("beetles/taxonomy_data.html", "beetles/fact_bulk.html", "beetles/knowledge_load.html"):
            src = (TEMPLATES / rel).read_text(encoding="utf-8")
            self.assertNotIn("includes/back_link.html", src, rel)
            self.assertNotIn("&larr; Taxonomy data", src, rel)
