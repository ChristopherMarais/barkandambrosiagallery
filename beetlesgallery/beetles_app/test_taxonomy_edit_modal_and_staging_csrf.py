"""
Tests for the redesigned tabbed Edit Fact modal (Correct / Add source / red Delete)
and Staging CSRF + AJAX reliability on Taxonomy Edit (/taxonomy/edit/).

Uses tiny synthetic fixtures only (never real knowledge-graph data).
"""
import json
import re
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import Client, override_settings
from django.urls import reverse

from beetlesgallery.beetles_app import areas
from beetlesgallery.beetles_app.models import AreaGrant, KnowledgeEdit, KnowledgeFact, TaxonEditLock
from beetlesgallery.beetles_app.test_knowledge import KnowledgeCase, small_release
from beetlesgallery.beetles_app.test_knowledge_edits import NEW

User = get_user_model()
ROOT = Path(settings.BASE_DIR) / "beetlesgallery"
STATIC = ROOT / "static"
TEMPLATES = ROOT / "templates"


def _extract_csrf_input(html):
    match = re.search(r'name="csrfmiddlewaretoken"\s+value="([^"]+)"', html)
    if not match:
        match = re.search(r'value="([^"]+)"\s+name="csrfmiddlewaretoken"', html)
    return match.group(1) if match else ""


@override_settings(FACTS_IN_BACKGROUND=False)
class EditFactModalTabsTests(KnowledgeCase):
    def setUp(self):
        super().setUp()
        self.load(small_release())
        self.editor = User.objects.create_user("modal_tabs_editor", password="pw")
        AreaGrant.objects.create(user=self.editor, area=areas.FACTS)
        self.client.force_login(self.editor)

    def test_edit_fact_modal_renders_accessible_three_tab_bar_and_red_delete_tab(self):
        resp = self.client.get(reverse("fact_card", args=["f1"]), {"edit": "1"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context["edit_kind"], "correct")
        self.assertFalse(resp.context["source_open"])
        html = resp.content.decode("utf-8")

        # Accessible segmented tab bar replacing raw radio labels
        self.assertIn('role="tablist"', html)
        self.assertIn('data-testid="edit-fact-tabs"', html)
        self.assertIn('data-testid="edit-tab-correct"', html)
        self.assertIn('data-testid="edit-tab-source"', html)
        self.assertIn('data-testid="edit-tab-delete"', html)
        self.assertIn("kg-edit-tab--danger", html)
        self.assertIn("<span>Modify</span>", html)
        self.assertIn("<span>Add source</span>", html)
        self.assertIn("<span>Delete</span>", html)
        self.assertNotIn("<span>Correct</span>", html)
        self.assertNotIn("Correct it", html)
        self.assertNotIn("Add a source", html)
        self.assertNotIn("Remove it", html)

        # Initial active tab is Correct; Supporting source (optional) starts collapsed
        self.assertIn('data-kg-kind="correct"', html)
        self.assertIn('data-testid="supporting-source-details">', html)
        self.assertNotIn('data-testid="supporting-source-details" open', html)
        self.assertIn("Supporting source (optional)", html)

        # Tab helper copy, red delete callout, dynamic labels, submit labels, and confirmation attributes
        self.assertIn("Edit the fields below. Only add a source if a new publication supports this change.", html)
        self.assertIn("Attach another published source that supports this fact.", html)
        self.assertIn("Deleting removes this fact from the taxon page. You can undo it later from Updates.", html)
        self.assertIn("Reason for modification", html)
        self.assertNotIn("Reason for correction", html)
        self.assertIn("Note (optional)", html)
        self.assertIn("Reason for deleting", html)
        self.assertIn('placeholder="Explain what changed and why"', html)
        self.assertIn('data-placeholder-source="Add any helpful context (optional)"', html)
        self.assertIn('data-placeholder-remove="Explain why this fact should be deleted"', html)
        self.assertIn("Save modification", html)
        self.assertNotIn("Save correction", html)
        self.assertIn("Delete fact", html)
        self.assertIn("Your username is shown beside the update.", html)
        self.assertIn('data-kg-confirm="Are you sure you want to save this fact update?"', html)
        self.assertIn('data-kg-confirm-delete="Are you sure you want to delete this fact from the taxon page?"', html)

    def test_supporting_source_auto_opens_when_draft_source_filled_or_on_add_source_tab(self):
        # 1. Validation refusal on Correct tab with Page populated opens Supporting source (optional)
        res_correct = self.client.post(
            reverse("fact_edit", args=["f1"]) + "?edit=1",
            {"kind": "correct", "label": "Picea abies", "where": "p. 99"},
        )
        self.assertEqual(res_correct.status_code, 400)
        self.assertEqual(res_correct.context["edit_kind"], "correct")
        self.assertTrue(res_correct.context["source_open"])
        self.assertContains(res_correct, 'data-testid="supporting-source-details" open', status_code=400)

        # 2. Validation refusal on Add source tab keeps Add source selected and source fields open
        res_source = self.client.post(
            reverse("fact_edit", args=["f1"]) + "?edit=1",
            {"kind": "source", "source": "not-a-valid-source"},
        )
        self.assertEqual(res_source.status_code, 400)
        self.assertEqual(res_source.context["edit_kind"], "source")
        self.assertTrue(res_source.context["source_open"])
        html_source = res_source.content.decode("utf-8")
        self.assertIn('data-kg-kind="source"', html_source)
        self.assertIn('data-testid="supporting-source-details" open', html_source)
        self.assertIn('placeholder="Add any helpful context (optional)"', html_source)

        # 3. Validation refusal on Delete tab keeps Delete selected and sets delete placeholder
        res_remove = self.client.post(
            reverse("fact_edit", args=["f1"]) + "?edit=1",
            {"kind": "remove", "note": ""},
        )
        self.assertEqual(res_remove.status_code, 400)
        self.assertEqual(res_remove.context["edit_kind"], "remove")
        self.assertFalse(res_remove.context["source_open"])
        html_remove = res_remove.content.decode("utf-8")
        self.assertIn('data-kg-kind="remove"', html_remove)
        self.assertIn('placeholder="Explain why this fact should be deleted"', html_remove)

    def test_dna_fact_without_boxes_defaults_to_add_source_tab_with_source_open(self):
        resp = self.client.get(reverse("fact_card", args=["dna:species:T-1:marker:COI"]), {"edit": "1"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context["edit_kind"], "source")
        self.assertTrue(resp.context["source_open"])
        html = resp.content.decode("utf-8")
        self.assertNotIn('data-testid="edit-tab-correct"', html)
        self.assertIn('data-testid="edit-tab-source"', html)
        self.assertIn('data-testid="edit-tab-delete"', html)
        self.assertIn('data-kg-kind="source"', html)
        self.assertIn('data-testid="supporting-source-details" open', html)

    def test_fact_add_keeps_source_fields_directly_visible_and_uncollapsed(self):
        resp = self.client.get(reverse("fact_add"), {"taxon": "species:T-1", "predicate": "has_host"})
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode("utf-8")
        self.assertIn('data-testid="required-source-fields"', html)
        self.assertNotIn("kg-source-optional", html)
        self.assertNotIn("Supporting source (optional)", html)
        self.assertIn("DOI or URL", html)
        self.assertIn("Only needed if this source is not in our list yet", html)
        self.assertIn("Note (optional)", html)

    def test_taxonomy_edit_info_modal_copy_and_css_js_tab_and_confirm_wiring(self):
        edit_page = self.client.get(reverse("taxonomy_edit")).content.decode("utf-8")
        self.assertIn("or delete it.", edit_page)
        self.assertNotIn("or remove it.", edit_page)

        css = (STATIC / "css" / "taxon_facts.css").read_text(encoding="utf-8")
        self.assertIn(".kg-edit-tab--danger { color: #b91c1c; }", css)
        self.assertIn("background: #fef2f2; border-color: #fca5a5; color: #b91c1c;", css)
        self.assertIn(".btn-primary.kg-btn-danger", css)
        self.assertIn("background-color: #dc2626;", css)
        self.assertIn('.kg-edit-form:has(input[name="kind"][value="source"]:checked) .kg-source-optional-summary { display: none; }', css)

        js = (STATIC / "js" / "taxon_facts.js").read_text(encoding="utf-8")
        for needle in (
            "function syncEditTabs(",
            "ArrowRight",
            "ArrowLeft",
            "Confirm fact deletion",
            "Are you sure you want to delete this fact from the taxon page?",
            "Delete fact",
            "kg-btn-danger",
            "Confirm fact update",
            "Confirm update",
        ):
            self.assertIn(needle, js)


@override_settings(
    STAGING=True,
    STAGING_ACCOUNT="stagedtesting",
    CSRF_COOKIE_NAME="staging_csrftoken",
    SESSION_COOKIE_NAME="staging_sessionid",
    FACTS_IN_BACKGROUND=False,
)
class StagingCsrfAndAjaxReliabilityTests(KnowledgeCase):
    def setUp(self):
        super().setUp()
        self.load(small_release())
        self.editor = User.objects.create_user(
            "stagedtesting",
            password="pw",
            is_superuser=True,
            is_staff=True,
        )
        AreaGrant.objects.create(user=self.editor, area=areas.FACTS)
        AreaGrant.objects.create(user=self.editor, area=areas.SPECIES)
        self.strict = Client(enforce_csrf_checks=True)
        self.strict.force_login(self.editor)

    def _prime_staging_csrf(self):
        res = self.strict.get(reverse("taxonomy_edit"))
        self.assertEqual(res.status_code, 200)
        self.assertIn("staging_csrftoken", self.strict.cookies)
        self.assertNotIn("csrftoken", self.strict.cookies)
        return self.strict.cookies["staging_csrftoken"].value

    def test_fact_edit_correct_source_and_remove_under_staging_csrf(self):
        cookie_token = self._prime_staging_csrf()

        # Fetch fact card over AJAX and verify form embeds a CSRF token
        card_res = self.strict.get(
            reverse("fact_card", args=["f1"]) + "?edit=1",
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(card_res.status_code, 200)
        form_token = _extract_csrf_input(card_res.content.decode("utf-8"))
        self.assertTrue(form_token)

        # 1. Correct fact under staging CSRF
        res_correct = self.strict.post(
            reverse("fact_edit", args=["f1"]) + "?edit=1",
            {
                "csrfmiddlewaretoken": form_token,
                "kind": "correct",
                "label": "Picea abies",
                "aspect": "breeding host",
                "note": "Corrected under staging CSRF",
            },
            HTTP_X_CSRFTOKEN=form_token,
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(res_correct.status_code, 200)
        self.assertContains(res_correct, "Saved.")

        # 2. Add source under staging CSRF (using header token from staging_csrftoken cookie)
        res_source = self.strict.post(
            reverse("fact_edit", args=["f1"]) + "?edit=1",
            {
                "csrfmiddlewaretoken": cookie_token,
                "kind": "source",
                **NEW,
            },
            HTTP_X_CSRFTOKEN=cookie_token,
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(res_source.status_code, 200)
        self.assertContains(res_source, "Saved.")

        # 3. Delete (remove) fact under staging CSRF
        res_remove = self.strict.post(
            reverse("fact_edit", args=["f1"]) + "?edit=1",
            {
                "csrfmiddlewaretoken": cookie_token,
                "kind": "remove",
                "note": "Deleted under staging CSRF",
            },
            HTTP_X_CSRFTOKEN=cookie_token,
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(res_remove.status_code, 200)
        self.assertContains(res_remove, "Saved.")
        self.assertTrue(
            KnowledgeEdit.objects.filter(fact_id="f1", kind=KnowledgeEdit.Kind.REMOVE, status=KnowledgeEdit.Status.ACCEPTED).exists()
        )

        # 4. Bad/missing CSRF on AJAX fact_edit returns JSON 403 (never a 302 redirect)
        bad_res = self.strict.post(
            reverse("fact_edit", args=["f4"]) + "?edit=1",
            {"kind": "remove", "note": "No token"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(bad_res.status_code, 403)
        payload = bad_res.json()
        self.assertTrue(payload["csrf_failed"])
        self.assertTrue(payload["error"])

    def test_lock_unlock_and_species_draft_stage_under_staging_csrf(self):
        token = self._prime_staging_csrf()

        # Lock acquire + unlock with staging_csrftoken
        lock_res = self.strict.post(
            reverse("taxon_edit_lock"),
            {"subject": "species:T-1", "csrfmiddlewaretoken": token},
            HTTP_X_CSRFTOKEN=token,
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(lock_res.status_code, 200)
        self.assertTrue(lock_res.json()["ok"])
        self.assertTrue(TaxonEditLock.objects.filter(subject="species:T-1", locked_by=self.editor).exists())

        unlock_res = self.strict.post(
            reverse("taxon_edit_unlock"),
            {"subject": "species:T-1", "csrfmiddlewaretoken": token},
            HTTP_X_CSRFTOKEN=token,
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(unlock_res.status_code, 200)
        self.assertFalse(TaxonEditLock.objects.filter(subject="species:T-1").exists())

        # Missing CSRF token on lock returns JSON 403
        bad_lock = self.strict.post(
            reverse("taxon_edit_lock"),
            {"subject": "species:T-1"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(bad_lock.status_code, 403)
        self.assertTrue(bad_lock.json()["csrf_failed"])

        # Species draft stage with staging_csrftoken header
        stage_res = self.strict.post(
            reverse("species_draft_stage"),
            data=json.dumps({
                "kind": "edit_species",
                "target_id": "T-1",
                "fields": {"tribe": "Stagedini"},
            }),
            content_type="application/json",
            HTTP_X_CSRFTOKEN=token,
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(stage_res.status_code, 200)
        self.assertTrue(stage_res.json()["ok"])

        # Missing CSRF token on species_draft_stage returns JSON 403
        bad_stage = self.strict.post(
            reverse("species_draft_stage"),
            data=json.dumps({"kind": "edit_species", "target_id": "T-1", "fields": {"tribe": "NoCsrf"}}),
            content_type="application/json",
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(bad_stage.status_code, 403)
        self.assertTrue(bad_stage.json()["csrf_failed"])

    def test_fact_id_with_slash_works_for_fact_card_and_fact_edit(self):
        token = self._prime_staging_csrf()
        slash_id = "dna:genus:Testus:marker:mRNA/EST"
        KnowledgeFact.objects.create(
            fact_id=slash_id,
            subject="genus:Testus",
            section=KnowledgeFact.Section.DNA,
            predicate="has_sequences",
            label="mRNA/EST",
            statement="Testus has mRNA/EST sequences",
            works=1,
            in_release=True,
        )

        card_url = reverse("fact_card", args=[slash_id])
        edit_url = reverse("fact_edit", args=[slash_id])
        self.assertEqual(card_url, f"/taxonomy/facts/{slash_id}/")
        self.assertEqual(edit_url, f"/taxonomy/facts/{slash_id}/edit/")

        card_res = self.strict.get(card_url + "?edit=1", HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertEqual(card_res.status_code, 200)
        self.assertContains(card_res, f'action="{edit_url}"')

        # Add source to slash fact_id
        res_src = self.strict.post(
            edit_url + "?edit=1",
            {"csrfmiddlewaretoken": token, "kind": "source", **NEW},
            HTTP_X_CSRFTOKEN=token,
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(res_src.status_code, 200)
        self.assertContains(res_src, "Saved.")

        # Delete slash fact_id
        res_del = self.strict.post(
            edit_url + "?edit=1",
            {"csrfmiddlewaretoken": token, "kind": "remove", "note": "Synthetic slash fact deletion"},
            HTTP_X_CSRFTOKEN=token,
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(res_del.status_code, 200)
        self.assertContains(res_del, "Saved.")
        self.assertTrue(
            KnowledgeEdit.objects.filter(
                fact_id=slash_id, kind=KnowledgeEdit.Kind.REMOVE, status=KnowledgeEdit.Status.ACCEPTED
            ).exists()
        )

    def test_js_csrf_helpers_ajax_headers_and_slash_fact_id_encoding(self):
        browser_html = (TEMPLATES / "beetles" / "taxonomy_browser.html").read_text(encoding="utf-8")
        species_js = (STATIC / "js" / "species_draft.js").read_text(encoding="utf-8")
        facts_js = (STATIC / "js" / "taxon_facts.js").read_text(encoding="utf-8")

        for source in (browser_html, species_js, facts_js):
            self.assertIn("#taxonomy-csrf-holder", source)
            self.assertIn('meta[name="csrf-token"]', source)
            self.assertIn("(?:staging_)?csrftoken=([^;]+)", source)
            self.assertIn("staging_csrftoken=([^;]+)", source)

        self.assertIn('credentials: "same-origin"', facts_js)
        self.assertIn('"X-Requested-With": "XMLHttpRequest"', facts_js)
        self.assertIn('headers["X-CSRFToken"] = csrf', facts_js)
        self.assertIn('String(id).split("/").map(encodeURIComponent).join("/")', facts_js)
        self.assertIn("err.serverMessage", facts_js)
