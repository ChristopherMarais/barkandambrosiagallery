"""
Comprehensive tests for the Taxonomy overhaul (PR 4):
  1. Chunked upload support for KG release ZIPs on /taxonomy/load/
  2. Representative example-image priority (validated -> single -> not label -> dorsal) & default Subfamily cards
  3. Clean taxon stats (no brackets), no "Open as a page" links, clickable compact daughter-taxa cards
  4. Species expand/collapse images with top "Show less" button + consistent collapsible sections
  5. Unified full-text search (/taxonomy/search-all/) without rank dropdown
  6. Flag-for-review-only UI (no Agree button, no public comments, no open-group prerequisite)
  7. Visual edit mode, TaxonEditLock (acquire/conflict/unlock/expiry/server enforcement), confirmation modal
  8. Restructured Edit facts tab and unified menu+modal Data tab

Uses tiny synthetic fixtures only (never real knowledge-graph data).
"""
import tempfile
import uuid
from datetime import timedelta
from pathlib import Path
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from beetlesgallery.beetles_app import areas, chunked_upload, knowledge
from beetlesgallery.beetles_app.models import (
    AreaGrant, KnowledgeComment, KnowledgeDescription, KnowledgeEdit,
    KnowledgeLoadJob, KnowledgeOpenGroup, KnowledgeRelease, KnowledgeVote, Synonym, TaxonEditLock,
)
from beetlesgallery.beetles_app.test_knowledge import KnowledgeCase, small_release
from beetlesgallery.beetles_app.test_knowledge_edits import NEW
from beetlesgallery.beetles_app.test_knowledge_load_web import make_release_zip
from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_beetle, make_image, make_taxon

User = get_user_model()


class ChunkedKnowledgeLoadTests(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.enterContext(override_settings(KNOWLEDGE_UPLOAD_DIR=self.tmp.name))
        self.loader = User.objects.create_user("kg_loader_only", password="pw")
        AreaGrant.objects.create(user=self.loader, area=areas.LOAD_DATA)
        make_taxon("T-1", scientific_name="Testus unus", genus="Testus", tribe="Testini", subfamily="Testinae")

    def _upload_in_chunks(self, payload, upload_id=None, chunk_size=128):
        uid = upload_id or str(uuid.uuid4())
        for offset in range(0, len(payload), chunk_size):
            res = self.client.post(reverse("upload_chunk"), {
                "upload_id": uid,
                "offset": offset,
                "total": len(payload),
                "chunk": SimpleUploadedFile("chunk", payload[offset:offset + chunk_size]),
            })
            self.assertEqual(res.status_code, 200, res.content)
        return uid

    def test_load_data_user_can_upload_chunks_and_check_status(self):
        self.client.force_login(self.loader)
        raw = make_release_zip()
        uid = self._upload_in_chunks(raw)
        status = self.client.get(reverse("upload_chunk_status"), {"upload_id": uid})
        self.assertEqual(status.status_code, 200)
        self.assertEqual(status.json(), {"received": len(raw)})

        # Plain user without UPLOAD or LOAD_DATA is still refused
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(reverse("upload_chunk_status"), {"upload_id": uid}).status_code, 403)
        chunked_upload.discard(self.loader, uid)

    def test_chunked_ajax_post_stages_release_and_discards_part_file(self):
        self.client.force_login(self.loader)
        raw = make_release_zip()
        uid = self._upload_in_chunks(raw)
        part = chunked_upload.part_path(self.loader, uid)
        self.assertTrue(part.exists())

        with mock.patch("beetlesgallery.beetles_app.tasks.load_knowledge_release_task.delay") as delay_mock:
            resp = self.client.post(
                reverse("knowledge_load"),
                {"version": "v0.1-synth", "zip_file_upload_id": uid, "zip_file_total": len(raw), "zip_file_name": "rel.zip"},
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )
        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertTrue(payload["success"])
        self.assertFalse(part.exists())
        job = KnowledgeLoadJob.objects.get()
        self.assertEqual(payload["job_id"], str(job.id))
        delay_mock.assert_called_once_with(str(job.id))
        self.assertEqual(job.status, KnowledgeLoadJob.Status.QUEUED)
        self.assertEqual(job.version, "v0.1-synth")
        self.assertTrue(Path(job.zip_path).is_file())

    def test_chunked_upload_id_param_and_error_cleanup(self):
        self.client.force_login(self.loader)
        bad = b"not a zip archive at all"
        uid = self._upload_in_chunks(bad, chunk_size=10)
        part = chunked_upload.part_path(self.loader, uid)
        self.assertTrue(part.exists())

        resp = self.client.post(
            reverse("knowledge_load"),
            {"version": "v0.2-bad", "chunked_upload_id": uid, "chunked_upload_total": len(bad), "chunked_upload_name": "bad.zip"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(resp.status_code, 400)
        data = resp.json()
        self.assertFalse(data["success"])
        self.assertIn("valid ZIP", data["error"])
        self.assertFalse(part.exists())
        self.assertFalse(KnowledgeLoadJob.objects.exists())

    def test_taxonomy_data_modal_wires_chunked_handler_without_back_links(self):
        self.client.force_login(self.loader)
        res = self.client.get(reverse("taxonomy_data"))
        self.assertEqual(res.status_code, 200)
        html = res.content.decode()
        self.assertIn('data-chunk-input="data_file"', html)
        self.assertIn('data-max-bytes="2147483648"', html)
        self.assertIn(f"const CHUNK_BYTES = {chunked_upload.CHUNK_BYTES};", html)
        self.assertIn("'form-upload-bulk-facts'", html)
        self.assertNotIn("&larr; Taxonomy data", html)


class RepresentativeImagePriorityTests(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        self.sf_a = make_taxon("P-1", scientific_name="Alpha one", genus="Alpha", tribe="Alphini", subfamily="Alphinae")
        self.sf_b = make_taxon("P-2", scientific_name="Beta one", genus="Beta", tribe="Betini", subfamily="Betinae")

    def _add_photo(self, taxon, stem, *, validated=False, beetles=1, multi_flag=None, aspect=None):
        img = make_image(
            thumb_small=f"thumbs/{stem}.jpg",
            image_file=f"full/{stem}.jpg",
            image_has_multiple_individuals=multi_flag,
        )
        for _ in range(beetles):
            make_beetle(img, taxon, bbox="validated" if validated else None, aspect=aspect)
        return img

    def test_strict_four_tier_priority_order_and_fallbacks(self):
        # 1. Unvalidated single dorsal (worst of validated vs unvalidated)
        self._add_photo(self.sf_a, "unval_dorsal", validated=False, beetles=1, aspect="Dorsal")
        # 2. Validated multi-beetle (2 rows) dorsal
        self._add_photo(self.sf_a, "val_tray_dorsal", validated=True, beetles=2, aspect="dorsal")
        # 3. Validated single row BUT image_has_multiple_individuals=True dorsal
        self._add_photo(self.sf_a, "val_multiflag_dorsal", validated=True, beetles=1, multi_flag=True, aspect="dorsal")
        # 4. Validated single label
        self._add_photo(self.sf_a, "val_single_label", validated=True, beetles=1, aspect="specimen Label")
        # 5. Validated single lateral
        self._add_photo(self.sf_a, "val_single_lateral", validated=True, beetles=1, aspect="lateral")
        # 6. Validated single dorsal (BEST!)
        self._add_photo(self.sf_a, "val_single_dorsal", validated=True, beetles=1, multi_flag=False, aspect="Dorsal view")

        photos, count = knowledge.images("P-1")
        self.assertEqual(count, 6)
        stems = [p["thumb"].rsplit("/", 1)[1] for p in photos]
        self.assertEqual(stems[0], "val_single_dorsal.jpg")
        self.assertEqual(stems[1], "val_single_lateral.jpg")
        self.assertEqual(stems[2], "val_single_label.jpg")
        # Both multi-beetle photos come after single-beetle photos, before unvalidated
        self.assertEqual(set(stems[3:5]), {"val_multiflag_dorsal.jpg", "val_tray_dorsal.jpg"})
        self.assertEqual(stems[5], "unval_dorsal.jpg")

        # Same winner in _thumbs, subfamily_thumbs, and AJAX species_images
        self.assertIn("val_single_dorsal.jpg", knowledge._thumbs("genus", "Alpha")["P-1"][0])
        self.assertIn("val_single_dorsal.jpg", knowledge.subfamily_thumbs()["Alphinae"][0])
        self.client.force_login(self.user)
        ajax = self.client.get(reverse("species_images"), {"species_id": "P-1"}).json()["images"]
        self.assertIn("val_single_dorsal.jpg", ajax[0]["thumb_url"])

    def test_graceful_fallback_when_only_unvalidated_label_exists(self):
        self._add_photo(self.sf_b, "only_label", validated=False, beetles=2, aspect="labels")
        thumbs = knowledge.subfamily_thumbs()
        self.assertIn("only_label.jpg", thumbs["Betinae"][0])

    def test_subfamilies_overview_counts_and_constant_queries(self):
        make_taxon("P-3", scientific_name="Alpha two", genus="Alpha", tribe="Alphini", subfamily="Alphinae")
        make_taxon("P-4", scientific_name="Alphon one", genus="Alphon", tribe="Alphonini", subfamily="Alphinae")
        self._add_photo(self.sf_a, "alpha_best", validated=True, aspect="dorsal")

        with CaptureQueriesContext(connection) as queries:
            overview = knowledge.subfamilies_overview()
        self.assertLessEqual(len(queries), 3)
        by_name = {sf["name"]: sf for sf in overview}
        self.assertEqual(by_name["Alphinae"]["tribes_count"], 2)
        self.assertEqual(by_name["Alphinae"]["genera_count"], 2)
        self.assertEqual(by_name["Alphinae"]["species_count"], 3)
        self.assertTrue(by_name["Alphinae"]["has_photo"])
        self.assertIn("alpha_best.jpg", by_name["Alphinae"]["thumb"])
        self.assertFalse(by_name["Betinae"]["has_photo"])
        # Subfamilies with photos appear before those without
        self.assertEqual(overview[0]["name"], "Alphinae")


class TaxonomyBrowserOverhaulTests(KnowledgeCase):
    def setUp(self):
        super().setUp()
        self.load(small_release())
        self.editor = User.objects.create_user("overhaul_editor", password="pw")
        AreaGrant.objects.create(user=self.editor, area=areas.FACTS)
        make_beetle(make_image(thumb_small="thumbs/dorsal.jpg"), self.one, bbox="validated", aspect="dorsal")
        Synonym.objects.create(taxon=self.one, name_id="SYN-1", described_scientific_name="Oldgenus antiquus")

    def test_default_subfamily_cards_and_no_open_as_page_links(self):
        html = self.client.get(reverse("taxonomy_browser")).content.decode()
        self.assertIn('data-testid="subfamilies-overview"', html)
        self.assertIn('setAttribute("data-testid", "subfamily-card")', html)
        self.assertIn('btn.dataset.taxonRank = "subfamily"', html)
        self.assertNotIn("Open as a page", html)
        self.assertIn('data-testid="show-less-images"', html)
        self.assertIn('data-testid="taxonomy-details-collapsible"', html)
        self.assertIn('data-testid="synonyms-collapsible"', html)

        overview = self.client.get(reverse("taxonomy_overview")).json()["subfamilies"]
        self.assertTrue(any(sf["name"] == "Scolytinae" for sf in overview))

    def test_clean_stats_no_brackets_and_compact_daughter_cards_without_photo_strip(self):
        sf_panel = self.client.get(reverse("group_page", args=["subfamily", "Scolytinae"]), {"panel": "1"}).content.decode()
        self.assertIn('<th scope="row">Tribes</th>', sf_panel)
        self.assertIn('<th scope="row">Genera</th>', sf_panel)
        self.assertIn('<th scope="row">Species</th>', sf_panel)
        self.assertNotIn("species)", sf_panel)
        self.assertNotIn("Open as a page", sf_panel)
        self.assertNotIn("kg-photos-group", sf_panel)
        self.assertIn('data-taxon-rank="tribe" data-taxon-name="Testini"', sf_panel)
        self.assertIn('class="kg-collapsible', sf_panel)

        genus_panel = self.client.get(reverse("group_page", args=["genus", "Testus"]), {"panel": "1"}).content.decode()
        self.assertIn('<th scope="row">Species</th>', genus_panel)
        self.assertNotIn('<th scope="row">Genera</th>', genus_panel)
        self.assertIn('data-taxon-rank="species" data-species-id="T-1"', genus_panel)

    def test_species_panel_uses_consistent_collapsible_sections(self):
        sp_panel = self.client.get(reverse("species_page", args=["T-1"]), {"panel": "1"}).content.decode()
        self.assertIn('<details class="kg-collapsible" open data-testid="glance-collapsible">', sp_panel)
        self.assertIn('<details class="kg-collapsible kg-section" id="kg-hosts"', sp_panel)
        self.assertIn('<details class="kg-collapsible kg-section" id="kg-places"', sp_panel)
        self.assertIn('<details class="kg-collapsible kg-section" id="kg-traits"', sp_panel)

    def test_unified_full_text_search_endpoint(self):
        url = reverse("taxonomy_search_all")
        self.client.logout()
        self.assertRedirectsToLogin(self.client.get(url, {"q": "Pinus"}))
        self.client.force_login(self.user)
        self.assertEqual(self.client.post(url).status_code, 405)
        self.assertEqual(self.client.get(url, {"q": "a"}).json(), {"results": []})

        # Taxon match
        taxon_res = self.client.get(url, {"q": "Testini"}).json()["results"]
        self.assertTrue(any(r["rank"] == "tribe" and r["name"] == "Testini" for r in taxon_res))

        # Synonym match
        syn_res = self.client.get(url, {"q": "antiquus"}).json()["results"]
        self.assertEqual(len(syn_res), 1)
        self.assertEqual((syn_res[0]["species_id"], syn_res[0]["match_reason"]), ("T-1", "Synonym"))
        self.assertIn("Oldgenus antiquus", syn_res[0]["snippet"])

        # KG host plant match
        host_res = self.client.get(url, {"q": "radiata"}).json()["results"]
        self.assertTrue(any(r["species_id"] == "T-1" and r["match_reason"] == "Host" for r in host_res))

        # KG distribution match
        place_res = self.client.get(url, {"q": "Chiapas"}).json()["results"]
        self.assertTrue(any(r["species_id"] == "T-1" and r["match_reason"] == "Distribution" for r in place_res))

        # KG morphology match
        trait_res = self.client.get(url, {"q": "tuberculate"}).json()["results"]
        self.assertTrue(any(r["species_id"] == "T-1" and r["match_reason"] == "Morphology" for r in trait_res))

        # KG description match
        KnowledgeDescription.objects.create(subject="species:T-2", citation="Monograph of UniqueTerm (1999)")
        desc_res = self.client.get(url, {"q": "UniqueTerm"}).json()["results"]
        self.assertTrue(any(r["species_id"] == "T-2" and r["match_reason"] == "Description" for r in desc_res))

    def test_flag_only_review_works_without_open_group(self):
        self.assertFalse(KnowledgeOpenGroup.objects.exists())
        card = self.client.get(reverse("fact_card", args=["f1"]))
        self.assertContains(card, 'data-testid="flag-fact-btn"')
        self.assertNotContains(card, "✓ Agree")
        self.assertNotContains(card, 'data-testid="comments"')
        # Flagging works immediately without an editor opening the group first
        res = self.client.post(
            reverse("fact_vote", args=["f1"]),
            {"says": "question", "reason": "doubtful", "text": "Needs verification"},
        )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(KnowledgeVote.objects.filter(fact_id="f1", agrees=False, reason="doubtful").count(), 1)
        self.assertEqual(KnowledgeComment.objects.filter(fact_id="f1", text="Needs verification").count(), 1)

        # Both regular users and editors see the subtle Flagged badge (no Agree counts or public comments);
        # editors also see the Flagged for review queue entry and note
        self.assertContains(self.client.get(reverse("species_page", args=["T-1"]), {"panel": "1"}), "kg-flagged-badge")
        self.client.force_login(self.editor)
        self.assertContains(self.client.get(reverse("species_page", args=["T-1"]), {"panel": "1"}), "kg-flagged-badge")
        queue = self.client.get(reverse("fact_changes"))
        self.assertEqual(queue.context["status"], "questioned")
        self.assertContains(queue, "Flagged for review")
        self.assertContains(queue, "Needs verification")


class TaxonEditLockAndConfirmationTests(KnowledgeCase):
    def setUp(self):
        super().setUp()
        self.load(small_release())
        self.editor_a = User.objects.create_user("lock_editor_a", password="pw")
        self.editor_b = User.objects.create_user("lock_editor_b", password="pw")
        AreaGrant.objects.create(user=self.editor_a, area=areas.FACTS)
        AreaGrant.objects.create(user=self.editor_b, area=areas.FACTS)

    def test_visual_edit_mode_banner_and_confirmation_attributes(self):
        self.client.force_login(self.editor_a)
        read_html = self.client.get(reverse("taxonomy_browser"), {"edit": "1"}).content.decode()
        self.assertNotIn('data-testid="taxonomy-edit-banner"', read_html)
        self.assertNotIn('data-testid="taxonomy-edit-toggle"', read_html)

        html = self.client.get(reverse("taxonomy_edit")).content.decode()
        self.assertIn('data-testid="taxonomy-edit-banner"', html)
        self.assertIn("Editing mode", html)
        self.assertIn('data-testid="taxonomy-lock-status"', html)
        self.assertNotIn('data-testid="taxonomy-exit-edit"', html)

        # Confirmation modal hooks exist on edit/add forms, NOT on Flag for review (read-only card)
        card_html = self.client.get(reverse("fact_card", args=["f1"]), {"edit": "1"}).content.decode()
        self.assertIn("data-kg-confirm=", card_html)
        self.assertNotIn('id="kg-why"', card_html)

        ro_card_html = self.client.get(reverse("fact_card", args=["f1"])).content.decode()
        flag_form = ro_card_html[
            ro_card_html.index('id="kg-why"'):ro_card_html.index("</form>", ro_card_html.index('id="kg-why"'))
        ]
        self.assertNotIn("data-kg-confirm", flag_form)

        add_html = self.client.get(reverse("fact_add"), {"taxon": "species:T-1", "predicate": "has_host"}).content.decode()
        self.assertIn("data-kg-confirm=", add_html)

    def test_lock_acquire_conflict_unlock_expiry_and_server_enforcement(self):
        lock_url = reverse("taxon_edit_lock")
        unlock_url = reverse("taxon_edit_unlock")

        # Non-editor gets 403 JSON
        self.client.force_login(self.user)
        self.assertEqual(self.client.post(lock_url, {"subject": "species:T-1"}).status_code, 403)

        # Editor A acquires lock
        self.client.force_login(self.editor_a)
        res_a = self.client.post(lock_url, {"subject": "species:T-1"})
        self.assertEqual(res_a.status_code, 200)
        self.assertTrue(res_a.json()["ok"])
        self.assertTrue(TaxonEditLock.objects.filter(subject="species:T-1", locked_by=self.editor_a).exists())

        # Editor A refreshing their own lock succeeds
        self.assertEqual(self.client.post(lock_url, {"subject": "species:T-1"}).status_code, 200)

        # Editor B gets 409 Conflict on lock endpoint AND server-side refusal on fact_edit & fact_add
        self.client.force_login(self.editor_b)
        res_b = self.client.post(lock_url, {"subject": "species:T-1"})
        self.assertEqual(res_b.status_code, 409)
        self.assertEqual(res_b.json()["locked_by"], "lock_editor_a")

        edit_refused = self.client.post(
            reverse("fact_edit", args=["f1"]) + "?edit=1",
            {"kind": "remove", "note": "Should be blocked"},
        )
        self.assertEqual(edit_refused.status_code, 409)
        self.assertContains(edit_refused, "currently locked for editing", status_code=409)
        self.assertFalse(KnowledgeEdit.objects.exists())

        add_refused = self.client.post(
            reverse("fact_add") + "?edit=1",
            {"taxon": "species:T-1", "predicate": "has_host", "label": "Abies alba", **NEW},
        )
        self.assertEqual(add_refused.status_code, 409)
        self.assertFalse(KnowledgeEdit.objects.exists())

        # Editor B cannot unlock Editor A's lock
        self.client.post(unlock_url, {"subject": "species:T-1"})
        self.assertTrue(TaxonEditLock.objects.filter(subject="species:T-1", locked_by=self.editor_a).exists())

        # Expired locks are cleaned up automatically and let Editor B take over
        TaxonEditLock.objects.filter(subject="species:T-1").update(
            updated_at=timezone.now() - timedelta(minutes=TaxonEditLock.LOCK_TIMEOUT_MINUTES + 1)
        )
        self.assertTrue(TaxonEditLock.objects.get(subject="species:T-1").is_expired())
        res_takeover = self.client.post(lock_url, {"subject": "species:T-1"})
        self.assertEqual(res_takeover.status_code, 200)
        self.assertEqual(TaxonEditLock.objects.get(subject="species:T-1").locked_by, self.editor_b)

        # Editor B releases lock cleanly
        self.assertEqual(self.client.post(unlock_url, {"subject": "species:T-1"}).status_code, 200)
        self.assertFalse(TaxonEditLock.objects.filter(subject="species:T-1").exists())


class EditFactsAndDataTabTests(KnowledgeCase):
    def setUp(self):
        super().setUp()
        self.load(small_release())
        self.editor = User.objects.create_user("tab_editor", password="pw")
        for grant in (areas.FACTS, areas.BULK_FACTS, areas.SPECIES, areas.LOAD_DATA):
            AreaGrant.objects.create(user=self.editor, area=grant)

    def test_edit_facts_workspace_heading_search_and_default_flagged_queue(self):
        KnowledgeVote.objects.create(fact_id="f1", user=self.user, agrees=False, reason="not_in_source")
        self.client.force_login(self.editor)
        res = self.client.get(reverse("fact_changes"))
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.context["status"], "questioned")
        html = res.content.decode()
        self.assertIn('<h1 class="page-title">Edit facts</h1>', html)
        self.assertIn('data-testid="edit-taxon-search"', html)
        self.assertIn("Flagged for review", html)
        self.assertIn('data-testid="view-update-history"', html)

        # Direct history links still work
        self.assertEqual(self.client.get(reverse("fact_changes"), {"status": "accepted"}).status_code, 200)
        self.assertEqual(self.client.get(reverse("fact_changes"), {"status": "declined"}).status_code, 200)
        self.assertEqual(self.client.get(reverse("fact_changes"), {"status": "undone"}).status_code, 200)

    def test_taxonomy_data_unified_menu_and_update_history_modal(self):
        KnowledgeRelease.objects.create(version="v0.9-synth", facts=10, sources=3)
        KnowledgeEdit.objects.create(
            kind="remove", status="accepted", subject="species:T-1", name="Testus unus",
            predicate="has_host", fact_id="f1", user=self.editor, decided_by=self.editor,
            decided_at=timezone.now(), note="Synthetic test removal",
        )
        self.client.force_login(self.editor)
        res = self.client.get(reverse("taxonomy_data"))
        self.assertEqual(res.status_code, 200)
        html = res.content.decode()
        self.assertIn('data-testid="open-bulk-facts"', html)
        self.assertIn('data-testid="open-upload-bulk-facts"', html)
        self.assertIn("v0.9-synth", html)
        self.assertIn('data-testid="open-species-tables"', html)
        self.assertIn('data-testid="open-update-history"', html)
        self.assertIn('data-testid="update-history-modal"', html)
        self.assertIn('data-testid="history-csv-link"', html)
        self.assertIn("Synthetic test removal", html)
