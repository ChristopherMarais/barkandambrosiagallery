"""Regression tests for PR B: core browse, annotate, taxonomy, data, pathogens perf and access guards."""
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import RequestFactory
from django.urls import reverse

from beetlesgallery.beetles_app import (
    access_switches,
    areas,
    game_queue,
    interaction_data,
)
from beetlesgallery.beetles_app.context_processors import (
    SPECIES_REF_LATEST_CACHE_KEY,
    clear_species_ref_cache,
    game_player,
    species_ref_status,
)
from beetlesgallery.beetles_app.models import (
    AreaGrant,
    Beetles,
    ImageLock,
    PathogenInteraction,
    PlayerScore,
    UpdateBatch,
)
from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_beetle, make_image, make_taxon
from beetlesgallery.beetles_app.views import (
    TAXONOMY_BROWSER_CACHE_KEY,
    TAXONOMY_OVERVIEW_CACHE_KEY,
    _build_annotate_filter_context,
    clear_taxonomy_browser_cache,
)

TEMPLATES = Path(settings.BASE_DIR, "beetlesgallery", "templates", "beetles")


class ContextProcessorPerfTests(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        clear_species_ref_cache()
        self.factory = RequestFactory()

    def test_species_ref_status_is_cached_and_invalidated_on_taxon_change(self):
        taxon = make_taxon(valid_species_id="9001", scientific_name="Ips typographus")
        req = self.factory.get("/")
        first = species_ref_status(req)
        self.assertIn("Last Sync:", first["species_ref_status"]["label"])
        self.assertIsNotNone(cache.get(SPECIES_REF_LATEST_CACHE_KEY))

        with self.assertNumQueries(0):
            second = species_ref_status(req)
        self.assertEqual(second["species_ref_status"]["label"], first["species_ref_status"]["label"])

        taxon.scientific_name = "Ips sexdentatus"
        taxon.save()
        self.assertIsNone(cache.get(SPECIES_REF_LATEST_CACHE_KEY))

    def test_game_player_context_processor_does_not_query_playerscore(self):
        PlayerScore.objects.create(player=self.user, score=42.0)
        req = self.factory.get("/")
        req.user = self.user
        with self.assertNumQueries(0):
            ctx = game_player(req)
        self.assertNotIn("game_player", ctx)
        self.assertIn("game_name", ctx)

        self.client.force_login(self.user)
        res = self.client.get(reverse("my_account"))
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.context["game_player"]["score"], 42)


class ViewsPerfAndGuardTests(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        clear_taxonomy_browser_cache()

    def test_taxonomy_browser_caches_payload_and_invalidates_on_beetle_change(self):
        self.client.force_login(self.user)
        taxon = make_taxon(
            valid_species_id="9010",
            subfamily="Scolytinae",
            tribe="Ipini",
            genus="Ips",
            species="typographus",
            scientific_name="Ips typographus",
        )
        res1 = self.client.get(reverse("taxonomy_tree_data"))
        self.assertEqual(res1.status_code, 200)
        self.assertIsNotNone(cache.get(TAXONOMY_BROWSER_CACHE_KEY))

        ov1 = self.client.get(reverse("taxonomy_overview"))
        self.assertEqual(ov1.status_code, 200)
        self.assertIsNotNone(cache.get(TAXONOMY_OVERVIEW_CACHE_KEY))

        img = make_image()
        make_beetle(image=img, taxon=taxon)
        self.assertIsNone(cache.get(TAXONOMY_BROWSER_CACHE_KEY))
        self.assertIsNone(cache.get(TAXONOMY_OVERVIEW_CACHE_KEY))

        res2 = self.client.get(reverse("taxonomy_tree_data"))
        self.assertEqual(res2.status_code, 200)
        self.assertIn('"imageCount": 1', res2.content.decode())

    def test_annotate_filter_context_uses_single_aggregate_and_excludes_deleted(self):
        taxon = make_taxon(valid_species_id="9020", scientific_name="Xyleborus affinis", genus="Xyleborus")
        img = make_image(photographer="Active Photog")
        make_beetle(image=img, taxon=taxon, collection_country="USA", specimen_type_status="Holotype")
        deleted_img = make_image(photographer="Deleted Photog")
        make_beetle(image=deleted_img, taxon=taxon, collection_country="Atlantis", is_deleted=True)

        with self.assertNumQueries(1):
            ctx = _build_annotate_filter_context()

        by_param = {f["param"]: f["options"] for _, flist in ctx for f in flist}
        self.assertIn("USA", by_param["country"])
        self.assertNotIn("Atlantis", by_param["country"])
        self.assertIn("Active Photog", by_param["photographer"])
        self.assertNotIn("Deleted Photog", by_param["photographer"])

    def test_beetle_detail_related_specimens_excludes_same_image_deleted_and_caps_at_24(self):
        self.client.force_login(self.user)
        main_img = make_image()
        main_roi = make_beetle(image=main_img, depicts_specimen="SPEC-100")
        make_beetle(image=main_img, depicts_specimen="SPEC-100")  # same image -> excluded
        deleted_img = make_image()
        make_beetle(image=deleted_img, depicts_specimen="SPEC-100", is_deleted=True)  # deleted -> excluded
        for _ in range(28):
            other_img = make_image()
            make_beetle(image=other_img, depicts_specimen="SPEC-100")

        res = self.client.get(reverse("beetle_detail", args=[main_roi.id]))
        self.assertEqual(res.status_code, 200)
        related = res.context["related_specimens"]
        self.assertEqual(len(related), 24)
        self.assertTrue(all(r.image_asset_id != main_img.id and not r.is_deleted for r in related))

    def test_stream_updates_uses_update_area_not_upload_for_update_batches(self):
        updater = get_user_model().objects.create_user("updater_only", password="pw")
        AreaGrant.objects.create(user=updater, area=areas.UPDATE)
        batch = UpdateBatch.objects.create(
            uploaded_by=updater,
            original_filename="meta.csv",
            status=UpdateBatch.Status.VALIDATED,
        )
        self.client.force_login(updater)
        res = self.client.get(reverse("stream_updates"))
        self.assertEqual(res.status_code, 200)
        self.assertIn(f"update_{batch.id}", res.json())

        uploader = get_user_model().objects.create_user("uploader_only", password="pw")
        AreaGrant.objects.create(user=uploader, area=areas.UPLOAD)
        batch2 = UpdateBatch.objects.create(
            uploaded_by=uploader,
            original_filename="meta2.csv",
            status=UpdateBatch.Status.VALIDATED,
        )
        self.client.force_login(uploader)
        res2 = self.client.get(reverse("stream_updates"))
        self.assertEqual(res2.status_code, 200)
        self.assertNotIn(f"update_{batch2.id}", res2.json())


class BulkValidateBatchingTests(PageBehaviourCase):
    def test_bulk_validate_batches_history_and_vouching(self):
        checker = get_user_model().objects.create_user("bulk_checker", password="pw")
        AreaGrant.objects.create(user=checker, area=areas.BULK_VALIDATE)
        self.client.force_login(checker)
        taxon = make_taxon(valid_species_id="9030", scientific_name="Dryocoetes autographus")
        img1 = make_image()
        roi1 = make_beetle(image=img1, bbox="unvalidated", taxon=taxon, aspect="dorsal", label_source=Beetles.LabelSource.COMMUNITY)
        img2 = make_image()
        roi2 = make_beetle(image=img2, bbox="unvalidated", taxon=taxon, aspect="lateral")

        res = self.client.post(reverse("bulk_validate"), {"image": [str(img1.pk), str(img2.pk)]})
        self.assertRedirects(res, reverse("bulk_validate"), fetch_redirect_response=False)

        for img, roi in ((img1, roi1), (img2, roi2)):
            img.refresh_from_db()
            roi.refresh_from_db()
            self.assertTrue(img.is_validated)
            self.assertTrue(roi.bbox_is_validated)
            self.assertEqual(roi.bbox_validated_by, checker)
            self.assertEqual(roi.label_source, Beetles.LabelSource.EXPERT)
            self.assertTrue(img.history.filter(is_validated=True, history_user=checker).exists())
            self.assertTrue(roi.history.filter(bbox_is_validated=True, history_user=checker).exists())


class InteractionCacheTests(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        interaction_data.clear_cache()

    def test_interaction_rows_cached_and_invalidated(self):
        row = PathogenInteraction.objects.create(
            beetle_host="Ips typographus",
            pathogen="Beauveria bassiana",
            category="Fungi",
        )
        first = interaction_data._rows()
        self.assertEqual(len(first), 1)
        self.assertIsNotNone(cache.get(interaction_data.CACHE_KEY))

        with self.assertNumQueries(0):
            second = interaction_data._rows()
        self.assertEqual(len(second), 1)

        row.pathogen = "Metarhizium anisopliae"
        row.save()
        self.assertIsNone(cache.get(interaction_data.CACHE_KEY))


class AnnotateApiPerfTests(PageBehaviourCase):
    def test_images_with_annotations_skips_full_game_queue_by_image_and_throttles_lock_cleanup(self):
        annotator = get_user_model().objects.create_user("annotator_perf", password="pw")
        AreaGrant.objects.create(user=annotator, area=areas.ANNOTATE)
        self.client.force_login(annotator)
        img = make_image()
        make_beetle(image=img, bbox="unvalidated")
        cache.delete("image_locks:cleanup_throttle")

        with mock.patch.object(game_queue, "by_image", side_effect=AssertionError("should not call by_image")), \
             mock.patch.object(ImageLock, "cleanup_expired_locks", return_value=0) as mock_cleanup:
            r1 = self.client.get("/api/v1/beetles/images-with-annotations/")
            r2 = self.client.get("/api/v1/beetles/images-with-annotations/")
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(mock_cleanup.call_count, 1)


class AccessGuardAndCopyTemplateTests(PageBehaviourCase):
    def test_detail_gates_flag_and_ai_buttons(self):
        img = make_image(image_file="originals/aa/bb/test.jpg")
        roi = make_beetle(image=img, bbox="unvalidated")
        self.client.force_login(self.user)

        page_default = self.client.get(reverse("beetle_detail", args=[roi.id])).content.decode()
        self.assertIn('data-testid="report-roi"', page_default)
        self.assertIn("Generate AI recommendation", page_default)

        access_switches.set_person(
            self.user,
            {areas.FLAG_IMAGES: access_switches.TAKEN, areas.AI_IDENTIFY: access_switches.TAKEN},
            self.superuser,
            access_switches.ACCOUNT,
        )
        page_restricted = self.client.get(reverse("beetle_detail", args=[roi.id])).content.decode()
        self.assertNotIn('data-testid="report-roi"', page_restricted)
        self.assertNotIn("Generate AI recommendation", page_restricted)

    def test_classify_gates_flag_ui_on_flag_images_area(self):
        self.client.force_login(self.user)
        page_default = self.client.get(reverse("tool_classify")).content.decode()
        self.assertIn('data-testid="ai-flag"', page_default)

        access_switches.set_person(
            self.user,
            {areas.FLAG_IMAGES: access_switches.TAKEN},
            self.superuser,
            access_switches.ACCOUNT,
        )
        page_restricted = self.client.get(reverse("tool_classify")).content.decode()
        self.assertNotIn('data-testid="ai-flag"', page_restricted)

    def test_data_management_has_no_stray_middot_when_only_taxonomy_data_visible(self):
        tax_only = get_user_model().objects.create_user("tax_only", password="pw")
        AreaGrant.objects.create(user=tax_only, area=areas.BULK_FACTS)
        self.client.force_login(tax_only)
        page = self.client.get(reverse("data_management")).content.decode()
        intro = page[page.index('data-testid="data-actions-intro"'):page.index("</p>", page.index('data-testid="data-actions-intro"'))]
        self.assertIn('data-testid="taxonomy-data-link"', intro)
        self.assertNotIn('data-testid="images-data-link"', intro)
        self.assertNotIn("&middot;", intro)

    def test_template_fixes_present(self):
        upload_tpl = (TEMPLATES / "upload_interactions.html").read_text(encoding="utf-8")
        self.assertNotIn("cannot be changed here", upload_tpl)
        self.assertIn("can also be corrected here", upload_tpl)

        preview_tpl = (TEMPLATES / "interactions_preview.html").read_text(encoding="utf-8")
        self.assertIn("left-0 md:left-auto md:right-0", preview_tpl)
        self.assertIn("{% if areas.pathogens_proposals %}", preview_tpl)
        self.assertIn("tabulator.min.js' %}\" defer></script>", preview_tpl)

        dl_tpl = (TEMPLATES / "includes" / "_gallery_download_buttons.html").read_text(encoding="utf-8")
        self.assertIn("Download all (", dl_tpl)
        self.assertIn("All matching data", dl_tpl)
        self.assertIn("All selected data", dl_tpl)
