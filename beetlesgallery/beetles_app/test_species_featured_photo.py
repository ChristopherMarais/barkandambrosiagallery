"""
Tests for manual representative-image overrides per species in the Taxonomy Browser
and the /tools/annotate/ controls + endpoint.

Uses small synthetic fixtures only (never real knowledge-graph data).
"""
import json
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import IntegrityError, connection, transaction
from django.test import Client, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from beetlesgallery.beetles_app import areas, knowledge, taxonomy_cache
from beetlesgallery.beetles_app.models import (
    AreaGrant,
    Beetles,
    ImageLock,
    SpeciesFeaturedImage,
    Taxon,
)
from beetlesgallery.beetles_app.testing import (
    PageBehaviourCase,
    make_beetle,
    make_image,
    make_taxon,
)

User = get_user_model()


class SpeciesFeaturedImageModelTests(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        self.taxon = make_taxon(
            valid_species_id="FEAT-1",
            scientific_name="Exemplus primus",
            genus="Exemplus",
            tribe="Exemplini",
            subfamily="Exemplinae",
        )
        self.img_a = make_image(thumb_small="thumbs/feat_a.webp", image_file="full/feat_a.jpg")
        self.img_b = make_image(thumb_small="thumbs/feat_b.webp", image_file="full/feat_b.jpg")
        self.roi_a = make_beetle(image=self.img_a, taxon=self.taxon, bbox="validated", aspect="dorsal")
        self.roi_b = make_beetle(image=self.img_b, taxon=self.taxon, bbox="unvalidated", aspect="lateral")

    def test_unique_per_valid_species_id_and_atomic_override(self):
        first = SpeciesFeaturedImage.objects.create(
            valid_species_id="FEAT-1",
            image_asset=self.img_a,
            beetle=self.roi_a,
            chosen_by=self.staff,
        )
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                SpeciesFeaturedImage.objects.create(
                    valid_species_id="FEAT-1",
                    image_asset=self.img_b,
                    beetle=self.roi_b,
                    chosen_by=self.staff,
                )

        updated, created = SpeciesFeaturedImage.objects.update_or_create(
            valid_species_id="FEAT-1",
            defaults={
                "image_asset": self.img_b,
                "beetle": self.roi_b,
                "chosen_by": self.superuser,
            },
        )
        self.assertFalse(created)
        self.assertEqual(updated.pk, first.pk)
        self.assertEqual(updated.image_asset_id, self.img_b.id)
        self.assertEqual(updated.beetle_id, self.roi_b.id)
        self.assertEqual(SpeciesFeaturedImage.objects.filter(valid_species_id="FEAT-1").count(), 1)

    def test_survives_taxon_table_reload(self):
        SpeciesFeaturedImage.objects.create(
            valid_species_id="FEAT-1",
            image_asset=self.img_b,
            beetle=self.roi_b,
            chosen_by=self.staff,
        )
        # Simulate migrate_taxonomy_to_db purging and reloading Taxon rows
        Taxon.objects.filter(valid_species_id="FEAT-1").delete()
        reloaded = make_taxon(
            valid_species_id="FEAT-1",
            scientific_name="Exemplus primus",
            genus="Exemplus",
            tribe="Exemplini",
            subfamily="Exemplinae",
        )
        Beetles.objects.filter(depicts_valid_name_id="FEAT-1").update(taxon=reloaded)

        self.assertTrue(
            SpeciesFeaturedImage.objects.filter(valid_species_id="FEAT-1", image_asset=self.img_b).exists()
        )
        photos, _ = knowledge.images("FEAT-1")
        self.assertEqual(photos[0]["beetle_id"], str(self.roi_b.id))

    def test_soft_deleting_featured_image_clears_override(self):
        SpeciesFeaturedImage.objects.create(
            valid_species_id="FEAT-1",
            image_asset=self.img_b,
            beetle=self.roi_b,
            chosen_by=self.staff,
        )
        self.img_b.delete(deleted_by=self.staff)
        self.assertFalse(SpeciesFeaturedImage.objects.filter(valid_species_id="FEAT-1").exists())
        photos, count = knowledge.images("FEAT-1")
        self.assertEqual(count, 1)
        self.assertEqual(photos[0]["beetle_id"], str(self.roi_a.id))

    def test_soft_deleting_roi_prunes_or_repoints_featured_record(self):
        # Add a second ROI for the same species on img_b
        roi_b2 = make_beetle(image=self.img_b, taxon=self.taxon, bbox="validated", aspect="dorsal")
        SpeciesFeaturedImage.objects.create(
            valid_species_id="FEAT-1",
            image_asset=self.img_b,
            beetle=self.roi_b,
            chosen_by=self.staff,
        )
        # Deleting roi_b keeps the featured record and repoints beetle to roi_b2
        self.roi_b.delete(deleted_by=self.staff)
        featured = SpeciesFeaturedImage.objects.get(valid_species_id="FEAT-1")
        self.assertEqual(featured.image_asset_id, self.img_b.id)
        self.assertEqual(featured.beetle_id, roi_b2.id)

        # Deleting the last live ROI for FEAT-1 on img_b removes the featured record
        roi_b2.delete(deleted_by=self.staff)
        self.assertFalse(SpeciesFeaturedImage.objects.filter(valid_species_id="FEAT-1").exists())


class SpeciesFeaturedPhotoPriorityTests(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        self.taxon_one = make_taxon(
            valid_species_id="PRIO-1",
            scientific_name="Priorityus alpha",
            genus="Priorityus",
            tribe="Prioritini",
            subfamily="Prioritinae",
        )
        self.taxon_two = make_taxon(
            valid_species_id="PRIO-2",
            scientific_name="Priorityus beta",
            genus="Priorityus",
            tribe="Prioritini",
            subfamily="Prioritinae",
        )

        # Best automatic photo: validated, single beetle, dorsal, with 96px thumbnail
        self.auto_img = make_image(
            thumb_small="thumbs/auto_best.webp",
            image_file="originals/aa/bb/auto_best.jpg",
            image_sha256="a" * 64,
            image_has_multiple_individuals=False,
            is_validated=True,
        )
        self.auto_roi = make_beetle(
            image=self.auto_img,
            taxon=self.taxon_one,
            bbox="validated",
            aspect="dorsal",
        )

        # Worst automatic photo: unvalidated, multi-beetle, lateral, NO 96px thumbnail yet
        self.manual_img = make_image(
            thumb_small="",
            image_file="originals/cc/dd/manual_pick.jpg",
            image_sha256="b" * 64,
            image_has_multiple_individuals=True,
            is_validated=False,
        )
        self.manual_roi_1 = make_beetle(
            image=self.manual_img,
            taxon=self.taxon_one,
            bbox="unvalidated",
            aspect="lateral",
        )
        self.manual_roi_2 = make_beetle(
            image=self.manual_img,
            taxon=self.taxon_two,
            bbox="unvalidated",
            aspect="ventral",
        )

    def test_manual_featured_beats_automatic_priority_and_no_thumb_everywhere(self):
        # Baseline automatic selection picks auto_img everywhere
        photos, count = knowledge.images("PRIO-1")
        self.assertEqual(count, 2)
        self.assertEqual(photos[0]["beetle_id"], str(self.auto_roi.id))

        cached_imgs = taxonomy_cache.get_species_images("PRIO-1")
        self.assertEqual(cached_imgs[0]["beetle_id"], str(self.auto_roi.id))

        genus_cards = {c["species_id"]: c for c in knowledge.children("genus", "Priorityus")}
        self.assertIn("auto_best.webp", genus_cards["PRIO-1"]["thumb"])

        overview = {c["name"]: c for c in knowledge.subfamilies_overview()}
        self.assertIn("auto_best.webp", overview["Prioritinae"]["thumb"])

        # Choose manual_img (unvalidated, multi-beetle, lateral, no thumb_small) as featured for PRIO-1
        SpeciesFeaturedImage.objects.create(
            valid_species_id="PRIO-1",
            image_asset=self.manual_img,
            beetle=self.manual_roi_1,
            chosen_by=self.staff,
        )

        # 1. knowledge.images() puts manual_img FIRST
        photos_after, count_after = knowledge.images("PRIO-1")
        self.assertEqual(count_after, 2)
        self.assertEqual(photos_after[0]["beetle_id"], str(self.manual_roi_1.id))
        self.assertIn(str(self.manual_img.id), photos_after[0]["full"])

        # 2. knowledge.children() at genus and tribe levels pick manual_img
        genus_cards_after = {c["species_id"]: c for c in knowledge.children("genus", "Priorityus")}
        self.assertIn(str(self.manual_img.id), genus_cards_after["PRIO-1"]["full"])

        tribe_cards_after = {c["raw_name"]: c for c in knowledge.children("tribe", "Prioritini")}
        self.assertIn(str(self.manual_img.id), tribe_cards_after["Priorityus"]["full"])

        # 3. knowledge.subfamilies_overview() picks manual_img with constant queries (0 N+1)
        with CaptureQueriesContext(connection) as queries:
            overview_after = {c["name"]: c for c in knowledge.subfamilies_overview()}
        self.assertLessEqual(len(queries), 3)
        self.assertIn(str(self.manual_img.id), overview_after["Prioritinae"]["full"])

        # 4. taxonomy_cache.get_species_images() and warm_species_images() put manual_img FIRST
        cached_after = taxonomy_cache.get_species_images("PRIO-1")
        self.assertEqual(cached_after[0]["beetle_id"], str(self.manual_roi_1.id))
        cache.clear()
        taxonomy_cache.warm_species_images()
        warmed = taxonomy_cache.get_species_images("PRIO-1")
        self.assertEqual(warmed[0]["beetle_id"], str(self.manual_roi_1.id))

        # 5. AJAX /taxonomy/species-images/ returns manual_img FIRST
        self.client.force_login(self.user)
        ajax = self.client.get(reverse("species_images"), {"species_id": "PRIO-1"}).json()["images"]
        self.assertEqual(ajax[0]["beetle_id"], str(self.manual_roi_1.id))

        # 6. Clearing featured record reverts everything back to automatic priority
        SpeciesFeaturedImage.objects.filter(valid_species_id="PRIO-1").delete()
        self.assertEqual(knowledge.images("PRIO-1")[0][0]["beetle_id"], str(self.auto_roi.id))
        self.assertEqual(taxonomy_cache.get_species_images("PRIO-1")[0]["beetle_id"], str(self.auto_roi.id))
        reverted_cards = {c["species_id"]: c for c in knowledge.children("genus", "Priorityus")}
        self.assertIn("auto_best.webp", reverted_cards["PRIO-1"]["thumb"])

    def test_stale_featured_row_is_ignored_cleanly_in_photo_priority_qs(self):
        SpeciesFeaturedImage.objects.create(
            valid_species_id="PRIO-1",
            image_asset=self.manual_img,
            beetle=self.manual_roi_1,
            chosen_by=self.staff,
        )
        # Simulate raw DB reassignment leaving a stale SpeciesFeaturedImage row behind
        Beetles.objects.filter(id=self.manual_roi_1.id).update(
            depicts_valid_name_id="PRIO-2",
            taxon=self.taxon_two,
        )
        photos, count = knowledge.images("PRIO-1")
        self.assertEqual(count, 1)
        self.assertEqual(photos[0]["beetle_id"], str(self.auto_roi.id))


class ToggleSpeciesFeaturedPhotoEndpointTests(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        self.url = reverse("toggle_species_featured_photo")
        self.taxon_one = make_taxon(
            valid_species_id="API-1",
            scientific_name="Apicus unus",
            genus="Apicus",
            tribe="Apicini",
            subfamily="Apicinae",
        )
        self.taxon_two = make_taxon(
            valid_species_id="API-2",
            scientific_name="Apicus duo",
            genus="Apicus",
            tribe="Apicini",
            subfamily="Apicinae",
        )
        self.img_auto = make_image(
            thumb_small="thumbs/api_auto.webp",
            image_file="originals/11/22/api_auto.jpg",
            image_sha256="1" * 64,
            is_validated=True,
        )
        self.roi_auto = make_beetle(image=self.img_auto, taxon=self.taxon_one, bbox="validated", aspect="dorsal")

        self.img_pick = make_image(
            thumb_small="thumbs/api_pick.webp",
            image_file="originals/33/44/api_pick.jpg",
            image_sha256="2" * 64,
            is_validated=False,
        )
        self.roi_pick = make_beetle(image=self.img_pick, taxon=self.taxon_one, bbox="unvalidated", aspect="lateral")

        self.annotator = User.objects.create_user("feat-annotator", password="pw")
        AreaGrant.objects.create(user=self.annotator, area=areas.ANNOTATE)

        self.boxes_only = User.objects.create_user("feat-boxes", password="pw")
        AreaGrant.objects.create(user=self.boxes_only, area=areas.BOXES)

    def _post_json(self, payload):
        return self.client.post(self.url, json.dumps(payload), content_type="application/json")

    def test_requires_annotate_permission_and_post_method(self):
        payload = {
            "image_asset_id": str(self.img_pick.id),
            "valid_species_id": "API-1",
            "featured": True,
        }
        # Anonymous -> login redirect
        self.assertRedirectsToLogin(self._post_json(payload))

        # Basic user -> 403 JSON
        self.client.force_login(self.user)
        res_basic = self._post_json(payload)
        self.assertEqual(res_basic.status_code, 403)
        self.assertIn("error", res_basic.json())

        # Boxes-only user -> 403 JSON
        self.client.force_login(self.boxes_only)
        res_boxes = self._post_json(payload)
        self.assertEqual(res_boxes.status_code, 403)

        # Annotator -> GET rejected (405), POST allowed (200)
        self.client.force_login(self.annotator)
        self.assertEqual(self.client.get(self.url).status_code, 405)
        res_ok = self._post_json(payload)
        self.assertEqual(res_ok.status_code, 200)
        self.assertTrue(res_ok.json()["ok"])

    def test_validates_inputs_species_membership_and_image_locks(self):
        self.client.force_login(self.annotator)

        # Missing asset/beetle ID
        self.assertEqual(self._post_json({"valid_species_id": "API-1", "featured": True}).status_code, 400)
        # Missing species ID
        self.assertEqual(self._post_json({"image_asset_id": str(self.img_pick.id), "featured": True}).status_code, 400)
        # Invalid featured value
        self.assertEqual(
            self._post_json({
                "image_asset_id": str(self.img_pick.id),
                "valid_species_id": "API-1",
                "featured": "maybe",
            }).status_code,
            400,
        )
        # Image does NOT depict API-2
        res_wrong = self._post_json({
            "image_asset_id": str(self.img_pick.id),
            "valid_species_id": "API-2",
            "featured": True,
        })
        self.assertEqual(res_wrong.status_code, 400)
        self.assertIn("Save the species assignment first", res_wrong.json()["error"])

        # Locked by another user -> 409
        ImageLock.objects.create(image_asset=self.img_pick, locked_by=self.staff)
        res_locked = self._post_json({
            "image_asset_id": str(self.img_pick.id),
            "valid_species_id": "API-1",
            "featured": True,
        })
        self.assertEqual(res_locked.status_code, 409)

        # Expired lock does NOT block
        ImageLock.objects.filter(image_asset=self.img_pick).update(
            updated_at=timezone.now() - timedelta(minutes=ImageLock.LOCK_TIMEOUT_MINUTES + 5)
        )
        res_after_expiry = self._post_json({
            "image_asset_id": str(self.img_pick.id),
            "valid_species_id": "API-1",
            "featured": True,
        })
        self.assertEqual(res_after_expiry.status_code, 200)

        # Deleted image -> 404
        self.img_pick.delete(deleted_by=self.annotator)
        res_deleted = self._post_json({
            "image_asset_id": str(self.img_pick.id),
            "valid_species_id": "API-1",
            "featured": True,
        })
        self.assertEqual(res_deleted.status_code, 404)

    def test_set_replace_clear_and_bump_media_cache_version(self):
        self.client.force_login(self.annotator)

        # Prime caches first
        before_imgs = taxonomy_cache.get_species_images("API-1")
        self.assertEqual(before_imgs[0]["beetle_id"], str(self.roi_auto.id))
        before_overview = {c["name"]: c for c in taxonomy_cache.get_overview()}
        self.assertIn("api_auto.webp", before_overview["Apicinae"]["thumb"])
        ver_before = taxonomy_cache.get_media_version()

        # 1. Set img_pick as featured (JSON POST)
        res1 = self._post_json({
            "image_asset_id": str(self.img_pick.id),
            "beetle_id": str(self.roi_pick.id),
            "valid_species_id": "API-1",
            "featured": True,
        })
        self.assertEqual(res1.status_code, 200)
        body1 = res1.json()
        self.assertTrue(body1["ok"])
        self.assertTrue(body1["featured"])
        self.assertFalse(body1["replaced_previous"])
        self.assertEqual(body1["valid_species_id"], "API-1")
        self.assertEqual(body1["image_asset_id"], str(self.img_pick.id))

        ver_after_set = taxonomy_cache.get_media_version()
        self.assertNotEqual(ver_before, ver_after_set)

        # Cached species images and overview update immediately
        self.assertEqual(taxonomy_cache.get_species_images("API-1")[0]["beetle_id"], str(self.roi_pick.id))
        after_overview = {c["name"]: c for c in taxonomy_cache.get_overview()}
        self.assertIn("api_pick.webp", after_overview["Apicinae"]["thumb"])

        # 2. Attempting to clear from img_auto does NOT delete img_pick's featured override
        res_other_clear = self._post_json({
            "image_asset_id": str(self.img_auto.id),
            "valid_species_id": "API-1",
            "featured": False,
        })
        self.assertEqual(res_other_clear.status_code, 200)
        self.assertFalse(res_other_clear.json()["featured"])
        self.assertTrue(res_other_clear.json()["other_featured_exists"])
        self.assertEqual(SpeciesFeaturedImage.objects.get(valid_species_id="API-1").image_asset_id, self.img_pick.id)

        # 3. Replace featured photo with img_auto (form POST using beetle_id)
        res2 = self.client.post(
            self.url,
            {"beetle_id": str(self.roi_auto.id), "valid_species_id": "API-1", "featured": "true"},
        )
        self.assertEqual(res2.status_code, 200)
        body2 = res2.json()
        self.assertTrue(body2["featured"])
        self.assertTrue(body2["replaced_previous"])
        self.assertEqual(SpeciesFeaturedImage.objects.get(valid_species_id="API-1").image_asset_id, self.img_auto.id)

        # 4. Clear featured photo from img_auto
        ver_before_clear = taxonomy_cache.get_media_version()
        res3 = self._post_json({
            "image_asset_id": str(self.img_auto.id),
            "valid_species_id": "API-1",
            "featured": False,
        })
        self.assertEqual(res3.status_code, 200)
        self.assertFalse(res3.json()["featured"])
        self.assertFalse(res3.json()["other_featured_exists"])
        self.assertFalse(SpeciesFeaturedImage.objects.filter(valid_species_id="API-1").exists())
        self.assertNotEqual(ver_before_clear, taxonomy_cache.get_media_version())

    @override_settings(CSRF_COOKIE_NAME="staging_csrftoken")
    def test_works_under_staging_csrf_cookie(self):
        strict = Client(enforce_csrf_checks=True)
        strict.force_login(self.annotator)
        page = strict.get(reverse("tool_annotate"))
        self.assertEqual(page.status_code, 200)
        self.assertIn("staging_csrftoken", strict.cookies)
        token = strict.cookies["staging_csrftoken"].value

        res = strict.post(
            self.url,
            json.dumps({
                "image_asset_id": str(self.img_pick.id),
                "valid_species_id": "API-1",
                "featured": True,
            }),
            content_type="application/json",
            HTTP_X_CSRFTOKEN=token,
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.json()["featured"])

    def test_annotation_api_reports_featured_state_and_prunes_on_species_change(self):
        # Add a second species ROI on img_pick so img_pick depicts both API-1 and API-2
        roi_pick_2 = make_beetle(image=self.img_pick, taxon=self.taxon_two, bbox="unvalidated", aspect="dorsal")
        SpeciesFeaturedImage.objects.create(
            valid_species_id="API-1",
            image_asset=self.img_pick,
            beetle=self.roi_pick,
            chosen_by=self.annotator,
        )
        # Another image is featured for API-2
        img_other_2 = make_image(thumb_small="thumbs/other2.webp", image_file="full/other2.jpg")
        roi_other_2 = make_beetle(image=img_other_2, taxon=self.taxon_two, bbox="validated", aspect="dorsal")
        SpeciesFeaturedImage.objects.create(
            valid_species_id="API-2",
            image_asset=img_other_2,
            beetle=roi_other_2,
            chosen_by=self.annotator,
        )

        self.client.force_login(self.annotator)

        # ImageAsset detail includes featured_species map for every depicted species
        asset_res = self.client.get(f"/api/v1/image-assets/{self.img_pick.id}/")
        self.assertEqual(asset_res.status_code, 200)
        featured_map = asset_res.json()["featured_species"]
        self.assertEqual(set(featured_map.keys()), {"API-1", "API-2"})
        self.assertTrue(featured_map["API-1"]["is_featured_for_species"])
        self.assertFalse(featured_map["API-1"]["other_featured_exists"])
        self.assertFalse(featured_map["API-2"]["is_featured_for_species"])
        self.assertTrue(featured_map["API-2"]["other_featured_exists"])

        # Beetles list includes is_featured_for_species / other_featured_exists on each ROI
        beetles_res = self.client.get(f"/api/v1/beetles/?image_asset={self.img_pick.id}&has_bbox=true")
        self.assertEqual(beetles_res.status_code, 200)
        rows = beetles_res.json()
        by_id = {r["id"]: r for r in (rows["results"] if isinstance(rows, dict) else rows)}
        self.assertTrue(by_id[str(self.roi_pick.id)]["is_featured_for_species"])
        self.assertFalse(by_id[str(self.roi_pick.id)]["other_featured_exists"])
        self.assertFalse(by_id[str(roi_pick_2.id)]["is_featured_for_species"])
        self.assertTrue(by_id[str(roi_pick_2.id)]["other_featured_exists"])

        # Reassigning roi_pick from API-1 to API-2 via PATCH prunes stale featured row for API-1
        patch_res = self.client.patch(
            f"/api/v1/beetles/{self.roi_pick.id}/",
            json.dumps({"depicts_valid_name_id": "API-2"}),
            content_type="application/json",
        )
        self.assertEqual(patch_res.status_code, 200)
        self.assertFalse(SpeciesFeaturedImage.objects.filter(valid_species_id="API-1").exists())
        patched = patch_res.json()
        self.assertFalse(patched["is_featured_for_species"])
        self.assertTrue(patched["other_featured_exists"])


class ToolAnnotateFeaturedPhotoUITests(PageBehaviourCase):
    def test_tool_annotate_renders_featured_photo_controls_and_staging_csrf(self):
        self.client.force_login(self.staff)
        res = self.client.get(reverse("tool_annotate"))
        self.assertEqual(res.status_code, 200)
        html = res.content.decode("utf-8")

        self.assertIn('data-testid="featured-species-card"', html)
        self.assertIn('data-testid="roi-featured-photo-control"', html)
        self.assertIn(reverse("toggle_species_featured_photo"), html)
        self.assertIn("Set as taxonomy photo", html)
        self.assertIn("Taxonomy species photo", html)
        self.assertIn("Replaces the current manual photo for this species.", html)
        self.assertIn("staging_csrftoken=([^;]+)", html)
        self.assertIn('name="csrfmiddlewaretoken"', html)
        self.assertIn("fi-rr-star", html)
        self.assertIn('data-featured-star="filled"', html)
        self.assertIn('class="w-4 h-4 shrink-0 text-green-600"', html)
        # Selected Taxonomy species photo uses a green filled star without a green highlight square
        featured_section = html[html.index("const FEATURED_STAR_FILLED_SVG"):html.index("async function toggleSpeciesFeaturedPhotoBtn")]
        self.assertNotIn("border-green-200", featured_section)
        self.assertNotIn("bg-green-50", featured_section)
        self.assertEqual(featured_section.count("${FEATURED_STAR_FILLED_SVG} Taxonomy species photo"), 2)

    def test_boxes_only_user_hides_featured_photo_mutation_controls(self):
        boxes_only = User.objects.create_user("ui-boxes-only", password="pw")
        AreaGrant.objects.create(user=boxes_only, area=areas.BOXES)
        self.client.force_login(boxes_only)
        html = self.client.get(reverse("tool_annotate")).content.decode("utf-8")
        self.assertIn("const CAN_EDIT_RECORDS = false;", html)
        self.assertIn("body.boxes-only .featured-photo-action", html)
