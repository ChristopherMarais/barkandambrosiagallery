"""
Adversarial security and regression tests for object-level scoped access control:
  1. Uploader ownership (import_validated, import_beetles, IBBI-AI Keep photo, and 0081 backfill)
  2. Scoped Image & ROI access (own uploads + ImageAssignment) and strict post-validation lock
  3. Cross-user IDOR isolation, atomic bulk_update poisoning protection, and privilege escalation blocks
  4. Scoped per-taxon-branch Taxonomy Fact editing (TaxonAssignment), section allowlists,
     post-validation fact locking, and strict separation from global fact validation / admin endpoints
"""
import importlib
import io
import json
import os
import tempfile
import uuid
from contextlib import redirect_stderr, redirect_stdout
from functools import partial
from unittest import mock

from django.apps import apps
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.core.cache import cache
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.base import ContentFile
from django.core.management import call_command
from django.db import connection
from django.test import override_settings
from django.urls import reverse
from PIL import Image

from beetlesgallery.beetles_app import (
    areas,
    classify_assist,
    knowledge_edits as edits,
    scoped_access,
    taxonomy_cache,
)
from beetlesgallery.beetles_app.knowledge_people import Refused
from beetlesgallery.beetles_app.knowledge_views import get_fact
from beetlesgallery.beetles_app.management.commands import process_single_upload as pipeline_command
from beetlesgallery.beetles_app.models import (
    AreaGrant,
    AssignmentAuditLog,
    Beetles,
    ImageAsset,
    ImageAssignment,
    ImageLock,
    KnowledgeEdit,
    KnowledgeFact,
    ModelPrediction,
    Taxon,
    TaxonAssignment,
    TaxonEditLock,
    UploadBatch,
)
from beetlesgallery.beetles_app.test_knowledge import KnowledgeCase, evidence, fact, small_release
from beetlesgallery.beetles_app.test_pages import PageTestCase
from beetlesgallery.beetles_app.test_pipeline_upload import image_bytes, make_csv, make_zip
from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_beetle, make_image, make_taxon

User = get_user_model()

CITATION = "Smith (2024). Scoped taxonomy test source. Journal of Beetles 14: 10-20"
NEW_SOURCE = {"source": "https://doi.org/10.1234/SCOPED.1", "citation": CITATION, "where": "p. 11"}


def _grant(user, *area_keys, allowed=True):
    for key in area_keys:
        AreaGrant.objects.update_or_create(user=user, area=key, defaults={"allowed": allowed})
    for attr in ("_granted_areas", "_removed_areas", "_switch_levels"):
        user.__dict__.pop(attr, None)


def _attach_jpeg(asset, size=(200, 100)):
    buf = io.BytesIO()
    Image.new("RGB", size, (120, 140, 160)).save(buf, format="JPEG")
    asset.image_file.save(f"{asset.id}.jpg", ContentFile(buf.getvalue()))
    asset.image_width, asset.image_height = size
    asset.save(update_fields=["image_width", "image_height"])


class ScopedAccessHelperAndServiceTests(PageTestCase):
    def setUp(self):
        super().setUp()
        self.alice = User.objects.create_user("scoped_alice", password="pw")
        self.bob = User.objects.create_user("scoped_bob", password="pw")
        self.inactive = User.objects.create_user("scoped_inactive", password="pw", is_active=False)
        self.curator = User.objects.create_user("scoped_curator", password="pw")
        _grant(self.curator, areas.ANNOTATE, areas.VALIDATE, areas.FACTS)

        self.ips_taxon = make_taxon(
            valid_species_id="1733",
            scientific_name="Ips typographus",
            genus="Ips",
            species="typographus",
            tribe="Ipini",
            subfamily="Scolytinae",
        )
        self.dendro_taxon = make_taxon(
            valid_species_id="2200",
            scientific_name="Dendroctonus ponderosae",
            genus="Dendroctonus",
            species="ponderosae",
            tribe="Hylurgini",
            subfamily="Scolytinae",
        )
        self.img1 = make_image(added_by=self.bob)
        self.img2 = make_image(added_by=self.bob)
        self.deleted_img = make_image(added_by=self.bob)
        self.deleted_img.delete(deleted_by=self.superuser)

    def test_global_has_area_never_broadens_for_scoped_users(self):
        own_img = make_image(added_by=self.alice)
        scoped_access.assign_images(self.superuser, self.alice, [self.img1.id])
        scoped_access.assign_taxon(self.superuser, self.alice, TaxonAssignment.Rank.GENUS, "Ips")

        self.assertTrue(scoped_access.can_open_annotate(self.alice))
        self.assertTrue(scoped_access.can_edit_image(self.alice, own_img))
        self.assertTrue(scoped_access.can_open_taxonomy_edit(self.alice))

        for area_key in (
            areas.BOXES,
            areas.ANNOTATE,
            areas.VALIDATE,
            areas.BULK_VALIDATE,
            areas.UPDATE,
            areas.FACTS,
            areas.FACTS_HOSTS,
            areas.FACTS_PLACES,
            areas.FACTS_TRAITS,
            areas.BULK_FACTS,
            areas.SPECIES,
            areas.LOAD_DATA,
        ):
            with self.subTest(area=area_key):
                self.assertFalse(areas.has_area(self.alice, area_key))

    def test_inactive_and_anonymous_users_fail_closed_everywhere(self):
        img = make_image(added_by=self.inactive)
        roi = make_beetle(image=img, bbox="unvalidated")
        ImageAssignment.objects.create(user=self.inactive, image_asset=self.img1, assigned_by=self.superuser)
        TaxonAssignment.objects.create(
            user=self.inactive,
            rank=TaxonAssignment.Rank.GENUS,
            taxon_value="Ips",
            sections=[],
            assigned_by=self.superuser,
        )

        for actor in (None, AnonymousUser(), self.inactive):
            with self.subTest(actor=actor):
                self.assertFalse(scoped_access.is_active_user(actor))
                self.assertFalse(scoped_access.has_any_scoped_image_access(actor))
                self.assertFalse(scoped_access.can_open_annotate(actor))
                self.assertFalse(scoped_access.can_access_image_in_annotate(actor, img))
                self.assertFalse(scoped_access.can_edit_image(actor, img))
                self.assertFalse(scoped_access.can_lock_image(actor, img))
                self.assertFalse(scoped_access.can_edit_roi(actor, roi))
                self.assertEqual(scoped_access.filter_accessible_images(ImageAsset.objects.all(), actor).count(), 0)
                self.assertEqual(scoped_access.filter_accessible_beetles(Beetles.objects.all(), actor).count(), 0)
                self.assertEqual(ImageAsset.objects.filter(scoped_access.editable_image_assets_q(actor)).count(), 0)
                self.assertFalse(scoped_access.has_any_taxon_assignment(actor))
                self.assertFalse(scoped_access.can_open_taxonomy_edit(actor))
                self.assertEqual(scoped_access.editable_sections_for_subject(actor, "species:1733"), set())
                self.assertFalse(scoped_access.can_edit_subject_section(actor, "species:1733", "hosts"))
                self.assertEqual(scoped_access.user_assigned_taxon_branches(actor), [])

    def test_subject_branch_keys_resolves_ancestors_only_and_fails_closed(self):
        self.assertEqual(
            scoped_access.subject_branch_keys("species:1733"),
            {
                ("species", "1733"),
                ("genus", "Ips"),
                ("tribe", "Ipini"),
                ("subfamily", "Scolytinae"),
            },
        )
        self.assertEqual(
            scoped_access.subject_branch_keys("genus:Ips"),
            {("genus", "Ips"), ("tribe", "Ipini"), ("subfamily", "Scolytinae")},
        )
        self.assertEqual(
            scoped_access.subject_branch_keys("tribe:Ipini"),
            {("tribe", "Ipini"), ("subfamily", "Scolytinae")},
        )
        self.assertEqual(
            scoped_access.subject_branch_keys("subfamily:Scolytinae"),
            {("subfamily", "Scolytinae")},
        )
        for bad in ("", None, 123, "../etc/passwd", "unknown:Ips", "species:999999", "genus:NoSuch", "genus:Ips\x00"):
            with self.subTest(bad=bad):
                self.assertEqual(scoped_access.subject_branch_keys(bad), set())

    def test_assignment_services_require_active_superuser_and_validate_inputs(self):
        inactive_su = User.objects.create_superuser("dead_su", "dead@example.com", "pw")
        inactive_su.is_active = False
        inactive_su.save(update_fields=["is_active"])

        for bad_actor in (None, AnonymousUser(), self.alice, self.curator, self.staff, inactive_su):
            with self.subTest(actor=bad_actor):
                with self.assertRaises(PermissionDenied):
                    scoped_access.assign_images(bad_actor, self.alice, [self.img1.id])
                with self.assertRaises(PermissionDenied):
                    scoped_access.revoke_images(bad_actor, self.alice, [self.img1.id])
                with self.assertRaises(PermissionDenied):
                    scoped_access.assign_taxon(bad_actor, self.alice, TaxonAssignment.Rank.GENUS, "Ips")
                with self.assertRaises(PermissionDenied):
                    scoped_access.revoke_taxon(bad_actor, 1)

        with self.assertRaises(ValidationError):
            scoped_access.assign_images(self.superuser, self.inactive, [self.img1.id])
        with self.assertRaises(ValidationError):
            scoped_access.assign_images(self.superuser, self.alice, ["not-a-uuid"])
        with self.assertRaises(ValidationError):
            scoped_access.assign_taxon(self.superuser, self.inactive, TaxonAssignment.Rank.GENUS, "Ips")
        with self.assertRaises(ValidationError):
            scoped_access.assign_taxon(self.superuser, self.alice, "kingdom", "Animalia")
        with self.assertRaises(ValidationError):
            scoped_access.assign_taxon(self.superuser, self.alice, TaxonAssignment.Rank.GENUS, "UnknownGenus")
        with self.assertRaises(ValidationError):
            scoped_access.assign_taxon(self.superuser, self.alice, TaxonAssignment.Rank.SPECIES, "999999")
        with self.assertRaises(ValidationError):
            scoped_access.assign_taxon(self.superuser, self.alice, TaxonAssignment.Rank.GENUS, "Ips", sections="hosts")
        with self.assertRaises(ValidationError):
            scoped_access.assign_taxon(self.superuser, self.alice, TaxonAssignment.Rank.GENUS, "Ips", sections=["bogus"])

        # Assign live images (soft-deleted image ignored, duplicate ignored)
        created = scoped_access.assign_images(
            self.superuser,
            self.alice,
            [self.img1.id, self.img2.id, self.deleted_img.id, self.img1.id],
            note="First batch",
        )
        self.assertEqual(created, 2)
        self.assertEqual(ImageAssignment.objects.filter(user=self.alice).count(), 2)
        self.assertEqual(scoped_access.assign_images(self.superuser, self.alice, [self.img1.id]), 0)

        # Revoke one, then revoke remaining
        self.assertEqual(scoped_access.revoke_images(self.superuser, self.alice, [self.img1.id]), 1)
        self.assertEqual(ImageAssignment.objects.filter(user=self.alice).count(), 1)
        self.assertEqual(scoped_access.revoke_images(self.superuser, self.alice, None), 1)
        self.assertEqual(ImageAssignment.objects.filter(user=self.alice).count(), 0)

        # Assign and update taxon assignment, then revoke
        assignment = scoped_access.assign_taxon(
            self.superuser,
            self.alice,
            TaxonAssignment.Rank.GENUS,
            "Ips",
            sections=["traits", "hosts"],
            note="Ips curator",
        )
        self.assertEqual(assignment.sections, ["hosts", "traits"])
        updated = scoped_access.assign_taxon(
            self.superuser,
            self.alice,
            TaxonAssignment.Rank.GENUS,
            "Ips",
            sections=[],
        )
        self.assertEqual(updated.pk, assignment.pk)
        self.assertEqual(updated.sections, [])
        self.assertTrue(scoped_access.revoke_taxon(self.superuser, assignment.pk))
        self.assertFalse(scoped_access.revoke_taxon(self.superuser, assignment.pk))

        actions = list(AssignmentAuditLog.objects.order_by("id").values_list("action", flat=True))
        self.assertEqual(
            actions,
            [
                AssignmentAuditLog.Action.ASSIGN_IMAGES,
                AssignmentAuditLog.Action.REVOKE_IMAGES,
                AssignmentAuditLog.Action.REVOKE_IMAGES,
                AssignmentAuditLog.Action.ASSIGN_TAXON,
                AssignmentAuditLog.Action.ASSIGN_TAXON,
                AssignmentAuditLog.Action.REVOKE_TAXON,
            ],
        )

    def test_nav_cache_invalidates_immediately_and_never_bypasses_live_auth(self):
        cache.clear()
        nav_key = scoped_access.scoped_nav_cache_key(self.alice.pk)

        # Prime nav cache as False/False
        self.assertFalse(scoped_access.can_open_annotate(self.alice, cached=True))
        self.assertFalse(scoped_access.can_open_taxonomy_edit(self.alice, cached=True))
        self.assertEqual(cache.get(nav_key), (False, False))

        # Uploading an image invalidates the nav cache immediately via post_save signal
        uploaded = make_image(added_by=self.alice)
        self.assertIsNone(cache.get(nav_key))
        scoped_access._clear_scoped_presence(self.alice)
        self.assertTrue(scoped_access.can_open_annotate(self.alice, cached=True))
        self.assertEqual(cache.get(nav_key), (True, False))

        # Soft-deleting the image invalidates the nav cache immediately
        uploaded.delete(deleted_by=self.superuser)
        self.assertIsNone(cache.get(nav_key))
        scoped_access._clear_scoped_presence(self.alice)
        self.assertFalse(scoped_access.can_open_annotate(self.alice, cached=True))

        # Assigning/revoking image and taxon immediately invalidate the nav cache
        scoped_access.assign_images(self.superuser, self.alice, [self.img1.id])
        self.assertIsNone(cache.get(nav_key))
        self.assertTrue(scoped_access.can_open_annotate(self.alice, cached=True))
        scoped_access.revoke_images(self.superuser, self.alice, [self.img1.id])
        self.assertIsNone(cache.get(nav_key))
        self.assertFalse(scoped_access.can_open_annotate(self.alice, cached=True))

        t_assign = scoped_access.assign_taxon(self.superuser, self.alice, TaxonAssignment.Rank.GENUS, "Ips")
        self.assertIsNone(cache.get(nav_key))
        self.assertTrue(scoped_access.can_open_taxonomy_edit(self.alice, cached=True))
        scoped_access.revoke_taxon(self.superuser, t_assign.pk)
        self.assertIsNone(cache.get(nav_key))
        scoped_access._clear_scoped_presence(self.alice)
        self.assertFalse(scoped_access.can_open_taxonomy_edit(self.alice, cached=True))

        # Poisoning the nav-display cache to (True, True) MUST NEVER bypass live authorization checks
        cache.set(nav_key, (True, True), 300)
        self.client.force_login(self.alice)
        self.assertFalse(scoped_access.can_open_annotate(self.alice))
        self.assertFalse(scoped_access.can_open_taxonomy_edit(self.alice))
        self.assertEqual(self.client.get(reverse("tool_annotate")).status_code, 403)
        self.assertEqual(self.client.get("/api/v1/image-assets/").status_code, 403)
        self.assertEqual(self.client.get(reverse("taxonomy_edit")).status_code, 403)
        self.assertEqual(self.client.post(reverse("taxon_edit_lock"), {"subject": "genus:Ips"}).status_code, 403)


class UploadOwnershipAndBackfillTests(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        lock_path = os.path.join(self.media_root, "upload_pipeline.lock")
        self.enterContext(
            mock.patch.object(
                pipeline_command,
                "upload_pipeline_lock",
                partial(pipeline_command.upload_pipeline_lock, lock_path),
            )
        )
        self.uploader = User.objects.create_user("batch_uploader", password="pw")
        self.second_uploader = User.objects.create_user("second_uploader", password="pw")
        self.taxon = make_taxon(valid_species_id="TAX-OWN-1", genus="Ips", species="typographus")

    def _quietly(self, *args, **options):
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            call_command(*args, stdout=io.StringIO(), stderr=io.StringIO(), **options)

    def test_upload_pipeline_sets_added_by_and_upload_batch_without_overwriting_owner(self):
        photo = image_bytes()
        rows = [{"full_path_at_import": "specimen_a.jpg", "depicts_valid_name_id": "TAX-OWN-1"}]
        batch = UploadBatch.objects.create(uploaded_by=self.uploader, original_filename="metadata.csv")
        batch.file.save("metadata.csv", ContentFile(make_csv(rows)), save=False)
        batch.zip_file.save("images.zip", ContentFile(make_zip({"specimen_a.jpg": photo})), save=False)
        batch.save()

        self._quietly("process_single_upload", id=str(batch.id))
        batch.refresh_from_db()
        self.assertEqual(batch.status, UploadBatch.Status.IMPORTED)

        asset = ImageAsset.objects.get()
        self.assertEqual(asset.added_by_id, self.uploader.id)
        self.assertEqual(asset.upload_batch_id, batch.id)
        self.assertTrue(scoped_access.can_edit_image(self.uploader, asset))
        self.assertFalse(scoped_access.can_edit_image(self.second_uploader, asset))

        # Re-uploading the identical photo bytes by another user must NOT steal ownership
        batch2 = UploadBatch.objects.create(uploaded_by=self.second_uploader, original_filename="metadata2.csv")
        batch2.file.save("metadata2.csv", ContentFile(make_csv(rows)), save=False)
        batch2.zip_file.save("images2.zip", ContentFile(make_zip({"specimen_a.jpg": photo})), save=False)
        batch2.save()

        self._quietly("process_single_upload", id=str(batch2.id))
        asset.refresh_from_db()
        self.assertEqual(asset.added_by_id, self.uploader.id)
        self.assertEqual(asset.upload_batch_id, batch.id)

    def test_import_beetles_command_sets_added_by_and_upload_batch(self):
        import pandas as pd

        with tempfile.TemporaryDirectory() as tmpdir:
            xlsx_path = os.path.join(tmpdir, "legacy.xlsx")
            pd.DataFrame(
                [{"full_path_at_import": "legacy_upload.jpg", "depicts_valid_name_id": "TAX-OWN-1"}]
            ).to_excel(xlsx_path, index=False)

            batch = UploadBatch.objects.create(uploaded_by=self.uploader, original_filename="legacy.xlsx")
            self._quietly("import_beetles", xlsx_path, batch_id=str(batch.id))

        asset = ImageAsset.objects.get()
        self.assertEqual(asset.added_by_id, self.uploader.id)
        self.assertEqual(asset.upload_batch_id, batch.id)

    def test_ibbi_keep_photo_grants_uploader_scoped_access(self):
        photo = image_bytes(size=(200, 120))
        result = {
            "status": "success",
            "model_used": "ibbi-test",
            "class_names": ["Ips typographus"],
            "detections": [{"box": [20, 10, 120, 90], "score": 0.92, "label": "Ips_typographus", "probs": [0.92]}],
        }
        outcome = classify_assist.save_classifier_submission(photo, "ibbi_keep.jpg", result, user=self.uploader)
        self.assertEqual(outcome, classify_assist.SAVED)

        asset = ImageAsset.objects.get()
        self.assertEqual(asset.added_by_id, self.uploader.id)
        self.assertTrue(scoped_access.can_open_annotate(self.uploader))
        self.assertTrue(scoped_access.can_edit_image(self.uploader, asset))
        self.assertFalse(areas.has_area(self.uploader, areas.BOXES))

    def test_migration_0081_backfills_missing_added_by_idempotently(self):
        mig = importlib.import_module("beetlesgallery.beetles_app.migrations.0081_backfill_image_added_by")

        # 1. Asset with missing added_by and valid creation history user -> backfilled
        missing_owner = make_image(added_by=None)
        missing_owner.history.filter(history_type="+").update(history_user_id=self.uploader.id)

        # 2. Asset that already has added_by -> never overwritten
        kept_owner = make_image(added_by=self.second_uploader)
        kept_owner.history.filter(history_type="+").update(history_user_id=self.uploader.id)

        # 3. Asset whose creation history has no user -> stays None safely
        orphan = make_image(added_by=None)
        orphan.history.filter(history_type="+").update(history_user_id=None)

        with connection.schema_editor() as schema_editor:
            mig.backfill_image_added_by(apps, schema_editor)
            # Re-run to verify idempotency
            mig.backfill_image_added_by(apps, schema_editor)

        missing_owner.refresh_from_db()
        kept_owner.refresh_from_db()
        orphan.refresh_from_db()
        self.assertEqual(missing_owner.added_by_id, self.uploader.id)
        self.assertEqual(kept_owner.added_by_id, self.second_uploader.id)
        self.assertIsNone(orphan.added_by_id)


class ScopedImageAndRoiSecurityTests(PageTestCase):
    def setUp(self):
        super().setUp()
        self.plain = User.objects.create_user("plain_user", password="pw")
        self.uploader = User.objects.create_user("img_uploader", password="pw")
        self.assignee = User.objects.create_user("img_assignee", password="pw")
        self.other = User.objects.create_user("other_uploader", password="pw")
        self.curator = User.objects.create_user("global_curator", password="pw")
        _grant(self.curator, areas.BOXES, areas.ANNOTATE, areas.VALIDATE, areas.AI_RECOMMEND)
        self.boxer = User.objects.create_user("global_boxer", password="pw")
        _grant(self.boxer, areas.BOXES)

        self.taxon_a = make_taxon(valid_species_id="101", genus="Ips", species="typographus", scientific_name="Ips typographus")
        self.taxon_b = make_taxon(valid_species_id="102", genus="Ips", species="pini", scientific_name="Ips pini")

        # Uploader's unvalidated image with two unvalidated ROIs
        self.own_img = make_image(added_by=self.uploader, is_validated=False, photographer="Initial")
        _attach_jpeg(self.own_img)
        self.own_roi = make_beetle(image=self.own_img, bbox="unvalidated", collection_country="USA")
        self.own_roi_2 = make_beetle(image=self.own_img, bbox="unvalidated", collection_country="Canada")

        # Uploader's validated image (locked read-only for scoped user)
        self.own_img_val = make_image(added_by=self.uploader, is_validated=True, photographer="Locked")
        self.own_roi_val = make_beetle(image=self.own_img_val, bbox="validated", collection_country="Germany")

        # Uploader's unvalidated image with one validated ROI + one unvalidated ROI
        self.own_partial_img = make_image(added_by=self.uploader, is_validated=False)
        self.own_partial_roi_val = make_beetle(image=self.own_partial_img, bbox="validated", collection_country="France")
        self.own_partial_roi_unval = make_beetle(image=self.own_partial_img, bbox="unvalidated", collection_country="Spain")

        # Other user's image + ROI
        self.other_img = make_image(added_by=self.other, is_validated=False, photographer="Other")
        _attach_jpeg(self.other_img)
        self.other_roi = make_beetle(image=self.other_img, bbox="unvalidated", collection_country="Brazil")

        # Image assigned to assignee by superuser
        self.assigned_img = make_image(added_by=self.other, is_validated=False, photographer="Assigned")
        self.assigned_roi = make_beetle(image=self.assigned_img, bbox="unvalidated", collection_country="Chile")
        scoped_access.assign_images(self.superuser, self.assignee, [self.assigned_img.id], note="Curate batch")

    def _patch(self, url, data):
        return self.client.patch(url, json.dumps(data), content_type="application/json")

    def _put(self, url, data):
        return self.client.put(url, json.dumps(data), content_type="application/json")

    def _post_json(self, url, data=None):
        return self.client.post(url, json.dumps(data or {}), content_type="application/json")

    def test_anonymous_and_plain_user_denied_on_annotate_and_api(self):
        # Anonymous
        self.client.logout()
        self.assertEqual(self.client.get(reverse("tool_annotate")).status_code, 302)
        for url in (
            "/api/v1/image-assets/",
            "/api/v1/beetles/",
            "/api/v1/beetles/images-with-annotations/",
        ):
            self.assertIn(self.client.get(url).status_code, (401, 403))

        # Plain account with zero uploads and zero assignments
        self.client.force_login(self.plain)
        self.assertEqual(self.client.get(reverse("tool_annotate")).status_code, 403)
        for url in (
            "/api/v1/image-assets/",
            "/api/v1/beetles/",
            "/api/v1/beetles/images-with-annotations/",
            f"/api/v1/image-assets/{self.own_img.id}/",
            f"/api/v1/beetles/{self.own_roi.id}/",
        ):
            self.assertEqual(self.client.get(url).status_code, 403)

        home = self.client.get(reverse("image_browser"))
        self.assertFalse(home.context["scoped_can_annotate"])

    def test_uploader_allowed_actions_and_scoped_listing(self):
        self.client.force_login(self.uploader)

        # Navigation flag + annotate page shell
        page = self.client.get(reverse("tool_annotate"))
        self.assertEqual(page.status_code, 200)
        self.assertTrue(page.context["scoped_can_annotate"])
        self.assertTrue(page.context["is_scoped_annotator"])
        self.assertContains(page, 'data-testid="scoped-annotate-banner"')
        self.assertContains(page, "const CAN_EDIT_RECORDS = true;")
        self.assertContains(page, "const CAN_VALIDATE = false;")
        self.assertContains(page, "const IS_SCOPED_ANNOTATOR = true;")
        self.assertNotContains(page, 'id="btn-delete-image"')

        # Scoped image list, beetle list, and images-with-annotations feed (zero leakage of other/assigned)
        own_ids = {str(self.own_img.id), str(self.own_img_val.id), str(self.own_partial_img.id)}
        res_imgs = self.client.get("/api/v1/image-assets/")
        self.assertEqual(res_imgs.status_code, 200)
        imgs_payload = res_imgs.json()
        img_rows = imgs_payload["results"] if isinstance(imgs_payload, dict) else imgs_payload
        self.assertEqual({row["id"] for row in img_rows}, own_ids)

        res_feed = self.client.get("/api/v1/beetles/images-with-annotations/")
        self.assertEqual(res_feed.status_code, 200)
        feed = res_feed.json()
        self.assertEqual({row["image_asset_id"] for row in feed["results"]}, own_ids)
        by_img = {row["image_asset_id"]: row for row in feed["results"]}
        self.assertTrue(by_img[str(self.own_img.id)]["can_edit"])
        self.assertFalse(by_img[str(self.own_img_val.id)]["can_edit"])
        self.assertEqual(feed["stats"]["images_validated"], 1)
        self.assertEqual(feed["stats"]["images_unvalidated"], 2)
        self.assertEqual(feed["stats"]["rois_validated"], 2)
        self.assertEqual(feed["stats"]["rois_unvalidated"], 3)

        res_beetles = self.client.get("/api/v1/beetles/")
        self.assertEqual(res_beetles.status_code, 200)
        beetles_payload = res_beetles.json()
        beetle_rows = beetles_payload["results"] if isinstance(beetles_payload, dict) else beetles_payload
        returned_roi_ids = {row["id"] for row in beetle_rows}
        self.assertNotIn(str(self.other_roi.id), returned_roi_ids)
        self.assertNotIn(str(self.assigned_roi.id), returned_roi_ids)

        # Lock, heartbeat, unlock own unvalidated image
        self.assertEqual(self._post_json(f"/api/v1/image-assets/{self.own_img.id}/lock/").status_code, 200)
        self.assertEqual(self._post_json(f"/api/v1/image-assets/{self.own_img.id}/heartbeat/").status_code, 200)
        self.assertEqual(self._post_json(f"/api/v1/image-assets/{self.own_img.id}/unlock/").status_code, 200)

        # Edit image metadata (added_by and upload_batch stay immutable even if submitted)
        patch_img = self._patch(
            f"/api/v1/image-assets/{self.own_img.id}/",
            {"photographer": "Updated Photo", "image_notes": "Clean dorsal view", "added_by": self.other.id},
        )
        self.assertEqual(patch_img.status_code, 200, patch_img.content)
        self.own_img.refresh_from_db()
        self.assertEqual(self.own_img.photographer, "Updated Photo")
        self.assertEqual(self.own_img.added_by_id, self.uploader.id)

        # Edit ROI box + species name + specimen metadata
        patch_roi = self._patch(
            f"/api/v1/beetles/{self.own_roi.id}/",
            {
                "bbox_x": 0.15,
                "bbox_y": 0.2,
                "bbox_width": 0.25,
                "bbox_height": 0.3,
                "depicts_valid_name_id": "101",
                "collection_country": "Mexico",
                "specimen_notes": "Verified antenna",
            },
        )
        self.assertEqual(patch_roi.status_code, 200, patch_roi.content)
        self.own_roi.refresh_from_db()
        self.assertAlmostEqual(self.own_roi.bbox_x, 0.15)
        self.assertEqual(self.own_roi.depicts_valid_name_id, "101")
        self.assertEqual(self.own_roi.collection_country, "Mexico")
        self.assertFalse(self.own_roi.bbox_is_validated)

        # Create a new unvalidated ROI on own unvalidated image, then delete it
        create_res = self._post_json(
            "/api/v1/beetles/",
            {
                "image_asset_id": str(self.own_img.id),
                "bbox_x": 0.55,
                "bbox_y": 0.55,
                "bbox_width": 0.2,
                "bbox_height": 0.2,
                "depicts_valid_name_id": "102",
            },
        )
        self.assertEqual(create_res.status_code, 201, create_res.content)
        new_roi_id = create_res.json()["id"]
        self.assertEqual(self.client.delete(f"/api/v1/beetles/{new_roi_id}/").status_code, 204)
        self.assertTrue(Beetles.objects.get(id=new_roi_id).is_deleted)

        # Accept AI suggestion on own unvalidated ROI -> COMMUNITY tier, never validated
        ModelPrediction.objects.create(
            roi=self.own_roi_2,
            valid_species_id="102",
            confidence=0.93,
            model_name="annotator:ibbi-test",
        )
        accept_res = self._post_json(
            f"/api/v1/beetles/{self.own_roi_2.id}/accept-ai-suggestion/",
            {"valid_species_id": "102"},
        )
        self.assertEqual(accept_res.status_code, 200, accept_res.content)
        self.own_roi_2.refresh_from_db()
        self.assertEqual(self.own_roi_2.depicts_valid_name_id, "102")
        self.assertEqual(self.own_roi_2.label_source, Beetles.LabelSource.COMMUNITY)
        self.assertFalse(self.own_roi_2.bbox_is_validated)

        # Bulk-update multiple own unvalidated ROIs (including non-hyphenated hex UUID)
        bulk_ok = self._patch(
            "/api/v1/beetles/bulk-update/",
            [
                {"id": self.own_roi.id.hex, "collection_country": "Peru"},
                {"id": str(self.own_roi_2.id), "collection_country": "Bolivia"},
            ],
        )
        self.assertEqual(bulk_ok.status_code, 200, bulk_ok.content)
        self.own_roi.refresh_from_db()
        self.own_roi_2.refresh_from_db()
        self.assertEqual(self.own_roi.collection_country, "Peru")
        self.assertEqual(self.own_roi_2.collection_country, "Bolivia")

        # beetle_detail shows Annotate link ONLY for own unvalidated image, NOT validated or other's
        detail_own = self.client.get(reverse("beetle_detail", args=[self.own_roi.id]))
        detail_val = self.client.get(reverse("beetle_detail", args=[self.own_roi_val.id]))
        detail_other = self.client.get(reverse("beetle_detail", args=[self.other_roi.id]))
        self.assertTrue(detail_own.context["can_annotate"])
        self.assertFalse(detail_val.context["can_annotate"])
        self.assertFalse(detail_other.context["can_annotate"])

    def test_cross_user_idor_blocked_with_zero_mutation(self):
        self.client.force_login(self.uploader)

        # Other user's ImageAsset endpoints
        self.assertEqual(self.client.get(f"/api/v1/image-assets/{self.other_img.id}/").status_code, 404)
        self.assertEqual(
            self._patch(f"/api/v1/image-assets/{self.other_img.id}/", {"photographer": "Hacked"}).status_code,
            404,
        )
        self.assertEqual(self.client.delete(f"/api/v1/image-assets/{self.other_img.id}/").status_code, 404)
        self.assertEqual(self._post_json(f"/api/v1/image-assets/{self.other_img.id}/lock/").status_code, 404)
        self.assertEqual(self._post_json(f"/api/v1/image-assets/{self.other_img.id}/heartbeat/").status_code, 404)
        self.assertEqual(self._post_json(f"/api/v1/image-assets/{self.other_img.id}/unlock/").status_code, 404)
        self.assertEqual(self.client.get(f"/api/v1/image-assets/{self.other_img.id}/download/").status_code, 404)
        self.assertEqual(self._post_json(f"/api/v1/image-assets/{self.other_img.id}/classify/").status_code, 403)

        # Other user's Beetles endpoints
        self.assertEqual(self.client.get(f"/api/v1/beetles/{self.other_roi.id}/").status_code, 404)
        self.assertEqual(
            self._patch(f"/api/v1/beetles/{self.other_roi.id}/", {"collection_country": "Hacked"}).status_code,
            404,
        )
        self.assertEqual(self.client.delete(f"/api/v1/beetles/{self.other_roi.id}/").status_code, 404)
        self.assertEqual(
            self._post_json(
                f"/api/v1/beetles/{self.other_roi.id}/accept-ai-suggestion/",
                {"valid_species_id": "101"},
            ).status_code,
            404,
        )

        # Attempt to create a new ROI on another user's image
        create_other = self._post_json(
            "/api/v1/beetles/",
            {
                "image_asset_id": str(self.other_img.id),
                "bbox_x": 0.1,
                "bbox_y": 0.1,
                "bbox_width": 0.2,
                "bbox_height": 0.2,
            },
        )
        self.assertEqual(create_other.status_code, 403)

        # Verify zero mutations occurred
        self.other_img.refresh_from_db()
        self.other_roi.refresh_from_db()
        self.assertEqual(self.other_img.photographer, "Other")
        self.assertFalse(self.other_img.is_deleted)
        self.assertEqual(self.other_roi.collection_country, "Brazil")
        self.assertFalse(self.other_roi.is_deleted)
        self.assertEqual(Beetles.objects.filter(image_asset=self.other_img, is_deleted=False).count(), 1)
        self.assertFalse(ImageLock.objects.filter(image_asset=self.other_img).exists())

    def test_post_validation_lock_blocks_scoped_users_but_allows_curator(self):
        self.client.force_login(self.uploader)

        # Validated image is completely locked for scoped uploader
        self.assertEqual(
            self._patch(f"/api/v1/image-assets/{self.own_img_val.id}/", {"photographer": "Mutated"}).status_code,
            403,
        )
        self.assertEqual(self._post_json(f"/api/v1/image-assets/{self.own_img_val.id}/lock/").status_code, 403)
        self.assertEqual(self._post_json(f"/api/v1/image-assets/{self.own_img_val.id}/heartbeat/").status_code, 403)
        self.assertEqual(self._post_json(f"/api/v1/image-assets/{self.own_img_val.id}/unlock/").status_code, 403)
        self.assertEqual(
            self._post_json(
                "/api/v1/beetles/",
                {
                    "image_asset_id": str(self.own_img_val.id),
                    "bbox_x": 0.2,
                    "bbox_y": 0.2,
                    "bbox_width": 0.2,
                    "bbox_height": 0.2,
                },
            ).status_code,
            403,
        )
        self.assertEqual(
            self._patch(f"/api/v1/beetles/{self.own_roi_val.id}/", {"collection_country": "Mutated"}).status_code,
            403,
        )
        self.assertEqual(self.client.delete(f"/api/v1/beetles/{self.own_roi_val.id}/").status_code, 403)
        ModelPrediction.objects.create(
            roi=self.own_roi_val,
            valid_species_id="101",
            confidence=0.95,
            model_name="annotator:ibbi-test",
        )
        self.assertEqual(
            self._post_json(
                f"/api/v1/beetles/{self.own_roi_val.id}/accept-ai-suggestion/",
                {"valid_species_id": "101"},
            ).status_code,
            403,
        )

        # Unvalidated image with one validated ROI and one unvalidated ROI:
        # validated ROI is locked, sibling unvalidated ROI remains editable!
        self.assertEqual(
            self._patch(f"/api/v1/beetles/{self.own_partial_roi_val.id}/", {"collection_country": "Mutated"}).status_code,
            403,
        )
        self.assertEqual(self.client.delete(f"/api/v1/beetles/{self.own_partial_roi_val.id}/").status_code, 403)
        self.assertEqual(
            self._patch(f"/api/v1/beetles/{self.own_partial_roi_unval.id}/", {"collection_country": "Portugal"}).status_code,
            200,
        )

        self.own_img_val.refresh_from_db()
        self.own_roi_val.refresh_from_db()
        self.own_partial_roi_val.refresh_from_db()
        self.assertEqual(self.own_img_val.photographer, "Locked")
        self.assertEqual(self.own_roi_val.collection_country, "Germany")
        self.assertEqual(self.own_partial_roi_val.collection_country, "France")

        # Assignee is also immediately locked once a curator validates assigned_img
        self.client.force_login(self.curator)
        self.assertEqual(self._post_json(f"/api/v1/image-assets/{self.assigned_img.id}/validate/").status_code, 200)
        self.client.force_login(self.assignee)
        self.assertEqual(
            self._patch(f"/api/v1/image-assets/{self.assigned_img.id}/", {"photographer": "Nope"}).status_code,
            403,
        )
        self.assertEqual(
            self._patch(f"/api/v1/beetles/{self.assigned_roi.id}/", {"collection_country": "Nope"}).status_code,
            403,
        )
        self.assertEqual(self._post_json(f"/api/v1/image-assets/{self.assigned_img.id}/lock/").status_code, 403)

        # Global curator still has full access to edit and unvalidate
        self.client.force_login(self.curator)
        self.assertEqual(
            self._patch(f"/api/v1/image-assets/{self.own_img_val.id}/", {"photographer": "Curator OK"}).status_code,
            200,
        )
        self.assertEqual(self._post_json(f"/api/v1/image-assets/{self.own_img_val.id}/unvalidate/").status_code, 200)

    def test_privilege_escalation_and_atomic_bulk_poison_blocked(self):
        self.client.force_login(self.uploader)

        # Validation & unvalidation endpoints strictly forbidden
        self.assertEqual(self._post_json(f"/api/v1/image-assets/{self.own_img.id}/validate/").status_code, 403)
        self.assertEqual(self._post_json(f"/api/v1/image-assets/{self.own_img_val.id}/unvalidate/").status_code, 403)
        self.assertEqual(self._post_json(f"/api/v1/beetles/{self.own_roi.id}/validate/").status_code, 403)
        self.assertEqual(self._post_json(f"/api/v1/beetles/{self.own_roi_val.id}/unvalidate/").status_code, 403)

        # Validation field smuggling via PATCH and POST
        self.assertEqual(self._patch(f"/api/v1/image-assets/{self.own_img.id}/", {"is_validated": True}).status_code, 403)
        self.assertEqual(self._patch(f"/api/v1/image-assets/{self.own_img.id}/", {"is_validated": "true"}).status_code, 403)
        self.assertEqual(self._patch(f"/api/v1/beetles/{self.own_roi.id}/", {"bbox_is_validated": True}).status_code, 403)
        self.assertEqual(self._patch(f"/api/v1/beetles/{self.own_roi.id}/", {"bbox_is_validated": "true"}).status_code, 403)
        self.assertEqual(
            self._post_json(
                "/api/v1/beetles/",
                {
                    "image_asset_id": str(self.own_img.id),
                    "bbox_x": 0.1,
                    "bbox_y": 0.1,
                    "bbox_width": 0.2,
                    "bbox_height": 0.2,
                    "bbox_is_validated": True,
                },
            ).status_code,
            403,
        )

        # ImageAsset DELETE & POST strictly require global ANNOTATE
        self.assertEqual(self.client.delete(f"/api/v1/image-assets/{self.own_img.id}/").status_code, 403)
        self.assertEqual(
            self._post_json("/api/v1/image-assets/", {"full_path_at_import": "forged.jpg"}).status_code,
            403,
        )

        # Restricted gallery tools: featured photo, bulk-validate, CSV update
        self.assertEqual(
            self._post_json(
                reverse("toggle_species_featured_photo"),
                {"image_asset_id": str(self.own_img.id), "valid_species_id": "101"},
            ).status_code,
            403,
        )
        self.assertEqual(self.client.get(reverse("bulk_validate")).status_code, 403)
        self.assertEqual(self.client.get(reverse("update_upload")).status_code, 403)

        # Moving ROI to another ImageAsset via PATCH, PUT, or bulk-update -> 403
        for payload in (
            {"image_asset_id": str(self.other_img.id)},
            {"image_asset_id": str(self.own_img_val.id)},
            {"image_asset_id": None},
            {"image_asset": str(self.other_img.id)},
        ):
            with self.subTest(move_payload=payload):
                self.assertEqual(self._patch(f"/api/v1/beetles/{self.own_roi.id}/", payload).status_code, 403)
        self.assertEqual(
            self._put(
                f"/api/v1/beetles/{self.own_roi.id}/",
                {"image_asset_id": str(self.other_img.id), "collection_country": "Moved"},
            ).status_code,
            403,
        )
        self.assertEqual(
            self._patch(
                "/api/v1/beetles/bulk-update/",
                [{"id": str(self.own_roi.id), "image_asset_id": str(self.other_img.id)}],
            ).status_code,
            403,
        )

        # Partial-poison bulk-update MUST reject entire batch with 403 and zero mutations
        poison_batches = [
            [
                {"id": str(self.own_roi.id), "collection_country": "PoisonA"},
                {"id": str(self.other_roi.id), "collection_country": "PoisonB"},
            ],
            [
                {"id": str(self.own_roi.id), "collection_country": "PoisonC"},
                {"id": str(self.own_roi_val.id), "collection_country": "PoisonD"},
            ],
            [
                {"id": str(self.own_roi.id), "collection_country": "PoisonE"},
                {"id": str(uuid.uuid4()), "collection_country": "PoisonF"},
            ],
            [
                {"id": str(self.own_roi.id), "collection_country": "PoisonG"},
                {"id": str(self.own_roi_2.id), "bbox_is_validated": True},
            ],
        ]
        for batch in poison_batches:
            with self.subTest(batch=batch):
                res = self._patch("/api/v1/beetles/bulk-update/", batch)
                self.assertEqual(res.status_code, 403)

        # Confirm zero side-effects across every escalation vector
        self.own_img.refresh_from_db()
        self.own_roi.refresh_from_db()
        self.own_roi_2.refresh_from_db()
        self.other_roi.refresh_from_db()
        self.assertFalse(self.own_img.is_deleted)
        self.assertFalse(self.own_img.is_validated)
        self.assertEqual(self.own_roi.image_asset_id, self.own_img.id)
        self.assertEqual(self.own_roi.collection_country, "USA")
        self.assertFalse(self.own_roi.bbox_is_validated)
        self.assertEqual(self.own_roi_2.collection_country, "Canada")
        self.assertFalse(self.own_roi_2.bbox_is_validated)
        self.assertEqual(self.other_roi.collection_country, "Brazil")

    def test_image_assignment_grant_and_immediate_revocation(self):
        self.client.force_login(self.assignee)
        self.assertEqual(self.client.get(reverse("tool_annotate")).status_code, 200)
        self.assertEqual(
            self._patch(f"/api/v1/beetles/{self.assigned_roi.id}/", {"collection_country": "Argentina"}).status_code,
            200,
        )

        # Revoke immediately cuts off ALL access
        scoped_access.revoke_images(self.superuser, self.assignee, [self.assigned_img.id])
        self.assertEqual(self.client.get(reverse("tool_annotate")).status_code, 403)
        self.assertEqual(self.client.get("/api/v1/image-assets/").status_code, 403)
        self.assertEqual(
            self._patch(f"/api/v1/beetles/{self.assigned_roi.id}/", {"collection_country": "AfterRevoke"}).status_code,
            403,
        )
        self.assertEqual(self._post_json(f"/api/v1/image-assets/{self.assigned_img.id}/lock/").status_code, 403)

        self.assigned_roi.refresh_from_db()
        self.assertEqual(self.assigned_roi.collection_country, "Argentina")

    def test_global_boxer_regression_unchanged(self):
        self.client.force_login(self.boxer)
        self.assertEqual(self.client.get("/api/v1/image-assets/").status_code, 200)
        # Can move box on gallery image, refused metadata and validation
        self.assertEqual(
            self._patch(f"/api/v1/beetles/{self.other_roi.id}/", {"bbox_x": 0.2, "bbox_y": 0.2, "bbox_width": 0.1, "bbox_height": 0.1}).status_code,
            200,
        )
        self.assertEqual(
            self._patch(f"/api/v1/beetles/{self.other_roi.id}/", {"collection_country": "Refused"}).status_code,
            403,
        )
        self.assertEqual(self._post_json(f"/api/v1/beetles/{self.other_roi.id}/validate/").status_code, 403)


def multi_branch_release():
    """Synthetic multi-branch taxonomy release with two tribes and three genera under SubA (no open groups)."""
    tables = small_release()
    tables["species"] = [
        {"species_id": "species:S-A1", "name": "GenA1 alpha", "genus": "GenA1", "tribe": "TribeA1"},
        {"species_id": "species:S-A2", "name": "GenA1 beta", "genus": "GenA1", "tribe": "TribeA1"},
        {"species_id": "species:S-A3", "name": "GenA2 gamma", "genus": "GenA2", "tribe": "TribeA1"},
        {"species_id": "species:S-B1", "name": "GenB1 delta", "genus": "GenB1", "tribe": "TribeA2"},
    ]
    tables["higher_taxa"] = [
        {"node_id": "subfamily:SubA", "name": "SubA", "size_min_mm": "1", "size_median_mm": "2", "size_max_mm": "3"},
        {"node_id": "tribe:TribeA1", "name": "TribeA1", "size_min_mm": "1", "size_median_mm": "2", "size_max_mm": "3"},
        {"node_id": "tribe:TribeA2", "name": "TribeA2", "size_min_mm": "1", "size_median_mm": "2", "size_max_mm": "3"},
        {"node_id": "genus:GenA1", "name": "GenA1", "size_min_mm": "1", "size_median_mm": "2", "size_max_mm": "3"},
        {"node_id": "genus:GenA2", "name": "GenA2", "size_min_mm": "1", "size_median_mm": "2", "size_max_mm": "3"},
        {"node_id": "genus:GenB1", "name": "GenB1", "size_min_mm": "1", "size_median_mm": "2", "size_max_mm": "3"},
    ]
    tables["size_estimates"] = []
    tables["nodes"].append({"node_id": "gbif:3", "node_type": "plant", "props": '{"gbif_family": "Pinaceae"}'})
    tables["country_regions"].append({"country_iso2": "DE", "country": "Germany", "continent": "Europe"})
    tables["facts"] = [
        fact("f_sub", "has_host", subject="subfamily:SubA", object="gbif:1", object_label="Pinus radiata D.Don", relations="host"),
        fact("f_tr1_h", "has_host", subject="tribe:TribeA1", object="gbif:1", object_label="Pinus radiata D.Don", relations="host"),
        fact("f_tr1_p", "occurs_in", subject="tribe:TribeA1", object="country:MX", object_label="Mexico", relations="recorded"),
        fact("f_g1_h", "has_host", subject="genus:GenA1", object="gbif:1", object_label="Pinus radiata D.Don", relations="host"),
        fact("f_sa1_h", "has_host", subject="species:S-A1", object="gbif:1", object_label="Pinus radiata D.Don", relations="host"),
        fact("f_sa1_p", "occurs_in", subject="species:S-A1", object="country:MX", object_label="Mexico", relations="recorded"),
        fact("f_sa2_h", "has_host", subject="species:S-A2", object="gbif:1", object_label="Pinus radiata D.Don", relations="host"),
        fact("f_g2_h", "has_host", subject="genus:GenA2", object="gbif:1", object_label="Pinus radiata D.Don", relations="host"),
        fact("f_sa3_h", "has_host", subject="species:S-A3", object="gbif:1", object_label="Pinus radiata D.Don", relations="host"),
        fact("f_tr2_h", "has_host", subject="tribe:TribeA2", object="gbif:1", object_label="Pinus radiata D.Don", relations="host"),
        fact("f_sb1_h", "has_host", subject="species:S-B1", object="gbif:1", object_label="Pinus radiata D.Don", relations="host"),
    ]
    tables["evidence"] = [evidence(row["fact_id"]) for row in tables["facts"]]
    tables["edges"] = []
    tables["conflicts"] = []
    tables["conflict_links"] = []
    tables["species_keys"] = []
    tables["descriptions"] = []
    return tables


@override_settings(FACTS_IN_BACKGROUND=False)
class ScopedTaxonomyBranchSecurityTests(KnowledgeCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        taxonomy_cache.clear_local_cache()
        Taxon.objects.all().delete()

        self.sa1 = make_taxon("S-A1", scientific_name="GenA1 alpha", genus="GenA1", species="alpha", tribe="TribeA1", subfamily="SubA")
        self.sa2 = make_taxon("S-A2", scientific_name="GenA1 beta", genus="GenA1", species="beta", tribe="TribeA1", subfamily="SubA")
        self.sa3 = make_taxon("S-A3", scientific_name="GenA2 gamma", genus="GenA2", species="gamma", tribe="TribeA1", subfamily="SubA")
        self.sb1 = make_taxon("S-B1", scientific_name="GenB1 delta", genus="GenB1", species="delta", tribe="TribeA2", subfamily="SubA")
        self.load(multi_branch_release())

        self.plain = User.objects.create_user("tax_plain", password="pw")
        self.genus_editor = User.objects.create_user("tax_genus_ed", password="pw")
        self.hosts_tribe_editor = User.objects.create_user("tax_tribe_hosts_ed", password="pw")
        self.global_facts = User.objects.create_user("tax_global_facts", password="pw")
        _grant(self.global_facts, areas.FACTS)

        self.genus_assignment = scoped_access.assign_taxon(
            self.superuser,
            self.genus_editor,
            TaxonAssignment.Rank.GENUS,
            "GenA1",
            sections=[],
            note="GenA1 specialist",
        )
        self.tribe_assignment = scoped_access.assign_taxon(
            self.superuser,
            self.hosts_tribe_editor,
            TaxonAssignment.Rank.TRIBE,
            "TribeA1",
            sections=[KnowledgeFact.Section.HOSTS],
            note="TribeA1 hosts only",
        )

    def _edit_fact(self, fact_id, kind="correct", **data):
        return self.client.post(reverse("fact_edit", args=[fact_id]) + "?edit=1", {"kind": kind, **data})

    def _add_fact(self, taxon, predicate="has_host", **data):
        return self.client.post(
            reverse("fact_add") + "?edit=1",
            {"taxon": taxon, "predicate": predicate, **NEW_SOURCE, **data},
        )

    def _lock(self, subject):
        return self.client.post(reverse("taxon_edit_lock"), {"subject": subject})

    def test_anonymous_and_plain_user_denied_taxonomy_edit_endpoints(self):
        self.client.logout()
        self.assertEqual(self.client.get(reverse("taxonomy_edit")).status_code, 302)
        self.assertEqual(self._lock("genus:GenA1").status_code, 302)
        self.assertEqual(self._edit_fact("f_sa1_h", label="Picea abies", note="x").status_code, 302)
        self.assertEqual(self._add_fact("species:S-A1", label="Picea abies").status_code, 302)

        self.client.force_login(self.plain)
        self.assertEqual(self.client.get(reverse("taxonomy_edit")).status_code, 403)
        self.assertEqual(self._lock("genus:GenA1").status_code, 403)
        self.assertEqual(self._edit_fact("f_sa1_h", label="Picea abies", note="x").status_code, 403)
        self.assertEqual(self._add_fact("species:S-A1", label="Picea abies").status_code, 403)
        self.assertEqual(self.client.post(reverse("fact_validate", args=["f_sa1_h"]), {"action": "validate"}).status_code, 403)

    def test_genus_scoped_editor_branch_isolation_and_full_unvalidated_edits(self):
        self.client.force_login(self.genus_editor)

        # Can open Taxonomy Edit and sees scoped banner
        edit_page = self.client.get(reverse("taxonomy_edit"))
        self.assertEqual(edit_page.status_code, 200)
        self.assertTrue(edit_page.context["scoped_can_edit_taxonomy"])
        self.assertContains(edit_page, 'data-testid="scoped-taxonomy-banner"')

        # Can lock exact genus and descendant species
        self.assertEqual(self._lock("genus:GenA1").status_code, 200)
        self.assertEqual(self._lock("species:S-A1").status_code, 200)
        self.assertEqual(self.client.post(reverse("taxon_edit_unlock"), {"all": "1"}).status_code, 200)

        # CANNOT lock sibling genus, sibling species, parent tribe, grandparent subfamily, or other tribe
        for forbidden_subject in (
            "genus:GenA2",
            "species:S-A3",
            "tribe:TribeA1",
            "subfamily:SubA",
            "tribe:TribeA2",
            "genus:GenB1",
            "species:S-B1",
        ):
            with self.subTest(lock_subject=forbidden_subject):
                self.assertEqual(self._lock(forbidden_subject).status_code, 403)
        self.assertFalse(TaxonEditLock.objects.exists())

        # Can modify, add source, remove, and add facts inside assigned branch (auto-accepted even in closed group)
        res_mod = self._edit_fact("f_sa1_h", kind="correct", label="Picea abies", note="Updated host")
        self.assertEqual(res_mod.status_code, 200)
        self.assertEqual(
            KnowledgeEdit.objects.filter(fact_id="f_sa1_h", kind="correct", status=KnowledgeEdit.Status.ACCEPTED).count(),
            1,
        )

        res_src = self._edit_fact("f_g1_h", kind="source", **NEW_SOURCE, note="Added ref")
        self.assertEqual(res_src.status_code, 200)
        self.assertEqual(
            KnowledgeEdit.objects.filter(fact_id="f_g1_h", kind="source", status=KnowledgeEdit.Status.ACCEPTED).count(),
            1,
        )

        res_add = self._add_fact("species:S-A2", predicate="has_host", label="Picea abies", note="New host record")
        self.assertEqual(res_add.status_code, 200)
        self.assertEqual(
            KnowledgeEdit.objects.filter(subject="species:S-A2", kind="add", status=KnowledgeEdit.Status.ACCEPTED).count(),
            1,
        )

        res_rem = self._edit_fact("f_sa2_h", kind="remove", note="Duplicate host record")
        self.assertEqual(res_rem.status_code, 200)
        self.assertEqual(
            KnowledgeEdit.objects.filter(fact_id="f_sa2_h", kind="remove", status=KnowledgeEdit.Status.ACCEPTED).count(),
            1,
        )

        before_edits = KnowledgeEdit.objects.count()

        # CANNOT edit or add facts on siblings or parent taxa -> 403, zero edits written
        for forbidden_fact in ("f_g2_h", "f_sa3_h", "f_tr1_h", "f_sub", "f_tr2_h", "f_sb1_h"):
            with self.subTest(forbidden_fact=forbidden_fact):
                self.assertEqual(
                    self._edit_fact(forbidden_fact, kind="correct", label="Picea abies", note="Escalate").status_code,
                    403,
                )
        for forbidden_subject in ("genus:GenA2", "species:S-A3", "tribe:TribeA1", "subfamily:SubA", "species:S-B1"):
            with self.subTest(forbidden_add=forbidden_subject):
                self.assertEqual(
                    self._add_fact(forbidden_subject, predicate="has_host", label="Picea abies").status_code,
                    403,
                )
        self.assertEqual(KnowledgeEdit.objects.count(), before_edits)

        # CANNOT call fact_validate on own assigned branch (JSON or HTML) -> 403
        val_url = reverse("fact_validate", args=["f_sa1_h"])
        self.assertEqual(
            self.client.post(
                val_url,
                {"action": "validate"},
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
                HTTP_ACCEPT="application/json",
            ).status_code,
            403,
        )
        self.assertEqual(self.client.post(val_url, {"action": "validate", "card": "1"}).status_code, 403)
        self.assertFalse(KnowledgeEdit.objects.filter(kind=KnowledgeEdit.Kind.VALIDATE).exists())

        # UI panel & card checks: assigned species shows edit button & NO validate button; sibling shows neither
        own_panel = self.client.get(reverse("species_page", args=["S-A1"]), {"panel": "1", "edit": "1"})
        self.assertEqual(own_panel.status_code, 200)
        self.assertContains(own_panel, "Add a fact")
        self.assertNotContains(own_panel, 'data-testid="fact-validate-btn"')

        sib_panel = self.client.get(reverse("species_page", args=["S-A3"]), {"panel": "1", "edit": "1"})
        self.assertEqual(sib_panel.status_code, 200)
        self.assertNotContains(sib_panel, "Add a fact")
        self.assertNotContains(sib_panel, 'data-testid="fact-validate-btn"')

    def test_validated_fact_locked_against_scoped_taxon_editor(self):
        # Global curator validates f_sa1_h
        self.client.force_login(self.global_facts)
        val_res = self.client.post(
            reverse("fact_validate", args=["f_sa1_h"]),
            {"action": "validate", "note": "Verified in monograph"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(val_res.status_code, 200)

        # Scoped genus editor is now strictly blocked from editing f_sa1_h
        self.client.force_login(self.genus_editor)
        self.assertFalse(scoped_access.can_edit_fact(self.genus_editor, get_fact("f_sa1_h"), check_db=True))
        for kind, extra in (
            ("correct", {"label": "Picea abies", "note": "Should fail"}),
            ("source", {**NEW_SOURCE, "note": "Should fail"}),
            ("remove", {"note": "Should fail"}),
        ):
            with self.subTest(kind=kind):
                self.assertEqual(self._edit_fact("f_sa1_h", kind=kind, **extra).status_code, 403)

        # Direct call to edits.suggest also refuses a scoped editor modifying a validated fact
        with self.assertRaises(Refused):
            edits.suggest(
                self.genus_editor,
                KnowledgeEdit.Kind.CORRECT,
                fact=get_fact("f_sa1_h"),
                typed={"label": "Picea abies"},
                note="Direct call bypass attempt",
            )

        # Fact card shows validated locked note and hides edit form / validate button
        card_res = self.client.get(reverse("fact_card", args=["f_sa1_h"]), {"edit": "1"})
        self.assertEqual(card_res.status_code, 200)
        self.assertContains(card_res, 'data-testid="fact-validated-locked-note"')
        self.assertNotContains(card_res, 'data-testid="fact-card-validate-btn"')

        # Global curator can still edit and unvalidate the validated fact
        self.client.force_login(self.global_facts)
        self.assertEqual(
            self._edit_fact("f_sa1_h", kind="correct", label="Picea abies", note="Curator fix").status_code,
            200,
        )
        self.assertEqual(
            self.client.post(reverse("fact_validate", args=["f_sa1_h"]), {"action": "unvalidate"}).status_code,
            200,
        )

    def test_section_restricted_tribe_assignment_enforces_section_allowlist(self):
        self.client.force_login(self.hosts_tribe_editor)

        # Allowed: hosts on tribe:TribeA1 and descendants (GenA1, GenA2, S-A1, S-A3)
        self.assertEqual(self._lock("tribe:TribeA1").status_code, 200)
        self.assertEqual(self._lock("species:S-A3").status_code, 200)
        self.assertEqual(self.client.post(reverse("taxon_edit_unlock"), {"all": "1"}).status_code, 200)

        self.assertEqual(
            self._edit_fact("f_tr1_h", kind="correct", label="Picea abies", note="Tribe host update").status_code,
            200,
        )
        self.assertEqual(
            self._edit_fact("f_sa3_h", kind="correct", label="Picea abies", note="Descendant host update").status_code,
            200,
        )
        self.assertEqual(
            self._add_fact("species:S-A1", predicate="has_host", label="Picea abies", note="Host added").status_code,
            200,
        )

        # Forbidden: places section even inside assigned tribe/species
        self.assertEqual(
            self._edit_fact("f_tr1_p", kind="correct", label="Germany", note="Not allowed").status_code,
            403,
        )
        self.assertEqual(
            self._edit_fact("f_sa1_p", kind="correct", label="Germany", note="Not allowed").status_code,
            403,
        )
        self.assertEqual(
            self._add_fact("species:S-A1", predicate="occurs_in", label="Germany", note="Not allowed").status_code,
            403,
        )
        self.assertEqual(
            self._add_fact("species:S-A1", predicate="has_measurement", label="2.0", note="Not allowed").status_code,
            403,
        )

        # Forbidden: hosts on parent subfamily or sibling tribe
        self.assertEqual(self._edit_fact("f_sub", kind="correct", label="Picea abies", note="Parent").status_code, 403)
        self.assertEqual(self._edit_fact("f_tr2_h", kind="correct", label="Picea abies", note="Sibling").status_code, 403)
        self.assertEqual(self._edit_fact("f_sb1_h", kind="correct", label="Picea abies", note="Sibling sp").status_code, 403)

    def test_malformed_subjects_and_forbidden_admin_taxonomy_endpoints_denied(self):
        self.client.force_login(self.genus_editor)

        for spoof in ("", "../", "unknown:foo", "species:NOPE", "genus:\x00", "genus:GenA2\x00"):
            with self.subTest(spoof=spoof):
                self.assertEqual(self._lock(spoof).status_code, 403)
                self.assertEqual(self._add_fact(spoof, predicate="has_host", label="Picea abies").status_code, 403)

        # Restricted endpoints stay strictly forbidden
        self.assertEqual(self.client.get(reverse("facts_bulk")).status_code, 403)
        self.assertEqual(self.client.post(reverse("species_draft_stage"), {}).status_code, 403)
        self.assertEqual(self.client.get(reverse("knowledge_load")).status_code, 403)
        self.assertEqual(self.client.get(reverse("changes_csv")).status_code, 403)

    def test_taxon_assignment_revocation_immediately_blocks_access(self):
        self.client.force_login(self.genus_editor)
        self.assertEqual(self.client.get(reverse("taxonomy_edit")).status_code, 200)

        scoped_access.revoke_taxon(self.superuser, self.genus_assignment.pk)
        self.assertEqual(self.client.get(reverse("taxonomy_edit")).status_code, 403)
        self.assertEqual(self._lock("genus:GenA1").status_code, 403)
        self.assertEqual(
            self._edit_fact("f_sa1_h", kind="correct", label="Picea abies", note="After revoke").status_code,
            403,
        )
        self.assertEqual(
            self._add_fact("species:S-A1", predicate="has_host", label="Picea abies").status_code,
            403,
        )
