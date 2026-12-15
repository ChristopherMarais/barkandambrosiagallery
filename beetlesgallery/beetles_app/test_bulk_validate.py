"""Multi-validate: unvalidated images with boxes, lock enforcement, ROI filters, and hard-to-validate filters."""
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.contrib.messages import get_messages
from django.urls import reverse
from django.utils import timezone

from beetlesgallery.beetles_app import areas, site_sections
from beetlesgallery.beetles_app.classify_assist import AI_PAGE_INSTITUTION
from beetlesgallery.beetles_app.models import AreaGrant, Beetles, ImageAsset, ImageLock, ModelPrediction
from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_beetle, make_image, make_taxon


class BulkValidateTests(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        self.checker = get_user_model().objects.create_user("checker", password="pw")
        AreaGrant.objects.create(user=self.checker, area=areas.BULK_VALIDATE)
        self.client.force_login(self.checker)
        self.taxon = make_taxon(
            valid_species_id="1733",
            subfamily="Scolytinae",
            tribe="Xyleborini",
            genus="Xyleborus",
            species="affinis",
            scientific_name="Xyleborus affinis",
        )
        self.open_image = make_image()
        self.roi = make_beetle(image=self.open_image, bbox="unvalidated", taxon=self.taxon)
        self.unnamed_image = make_image()
        make_beetle(image=self.unnamed_image, bbox="unvalidated")
        self.boxless = make_image()
        make_beetle(image=self.boxless)
        self.done = make_image(is_validated=True)
        make_beetle(image=self.done, bbox="validated")

    def listed(self, **params):
        page = self.client.get(reverse("bulk_validate"), params)
        return {str(i.pk) for i in page.context["page"].object_list}

    def test_only_people_with_the_permission_get_in(self):
        self.client.force_login(self.staff)   # the curator preset does not include bulk validation
        self.assertEqual(self.client.get(reverse("bulk_validate")).status_code, 403)
        self.assertNotIn('data-testid="tab-images-bulk_validate"', self.client.get(reverse("beetles_image_browser")).content.decode())
        self.client.force_login(self.checker)
        browser = self.client.get(reverse("beetles_image_browser")).content.decode()
        self.assertIn('data-testid="tab-images-bulk_validate"', browser)
        self.assertIn(">Multi-validate</a>", browser)

    def test_tab_and_page_renamed_to_multi_validate(self):
        images_section = site_sections.BY_KEY["images"]
        bulk_tab = next(t for t in images_section.tabs if t.key == "bulk_validate")
        self.assertEqual(bulk_tab.label, "Multi-validate")
        self.assertEqual(areas.TAB_LABELS[("images", "bulk_validate")], "Multi-validate")
        page = self.client.get(reverse("bulk_validate")).content.decode()
        self.assertIn("<title>Multi-validate | Bark & Ambrosia Beetle Gallery</title>", page)
        self.assertIn('<h1 class="page-title">Multi-validate</h1>', page)

    def test_it_lists_unvalidated_images_with_boxes(self):
        self.assertEqual(self.listed(), {str(self.open_image.pk), str(self.unnamed_image.pk)})
        page = self.client.get(reverse("bulk_validate")).content.decode()
        self.assertIn("Xyleborus affinis", page)
        self.assertNotIn(f"?image={self.open_image.pk}", page)
        AreaGrant.objects.create(user=self.checker, area=areas.BOXES)
        page_with_boxes = self.client.get(reverse("bulk_validate")).content.decode()
        self.assertIn(f"?image={self.open_image.pk}", page_with_boxes)
        self.assertIn(">Annotate</a>", page_with_boxes)
        self.assertNotIn(">Open</a>", page_with_boxes)

    def test_card_shows_top_left_checkbox_and_full_non_duplicated_species(self):
        long_taxon = make_taxon(
            valid_species_id="9991",
            scientific_name="Cryptocarenus diadematus subspecies longissimus",
        )
        img = make_image(image_width=1200, image_height=800)
        roi = make_beetle(image=img, bbox="unvalidated", taxon=long_taxon, depicts_specimen="UF-42")
        ModelPrediction.objects.create(roi=roi, valid_species_id="9991", taxon=long_taxon, confidence=0.64, model_name="ibbi")

        page = self.client.get(reverse("bulk_validate"), {"q": "longissimus"}).content.decode()
        # Checkbox sits in top-left thumbnail badge, ahead of ROI details and summary caption
        pick_at = page.index('class="bv-pick-badge"')
        rois_at = page.index('data-testid="bulk-rois"')
        caption_at = page.index('data-testid="bulk-caption"')
        self.assertLess(pick_at, rois_at)
        self.assertLess(rois_at, caption_at)
        # Full species name wraps cleanly (no truncate on ROI name) and is shown once, not duplicated in caption
        self.assertIn("bv-species wrap-break-word", page)
        self.assertEqual(page.count("<i>Cryptocarenus diadematus subspecies longissimus</i>"), 1)
        self.assertIn("UF-42", page)
        self.assertIn("AI 64%", page)

    def test_filters(self):
        self.assertEqual(self.listed(named="1"), {str(self.open_image.pk)})
        self.assertEqual(self.listed(q="affinis"), {str(self.open_image.pk)})
        Beetles.objects.filter(pk=self.roi.pk).update(label_source="external")   # a source both before and after #464
        self.assertEqual(self.listed(source="external"), {str(self.open_image.pk)})

    def test_validating_the_ticked_images(self):
        response = self.client.post(reverse("bulk_validate"), {"image": [self.open_image.pk, self.done.pk, self.boxless.pk]})
        self.assertRedirects(response, reverse("bulk_validate"), fetch_redirect_response=False)
        self.assertTrue(ImageAsset.objects.get(pk=self.open_image.pk).is_validated)
        roi = Beetles.objects.get(pk=self.roi.pk)
        self.assertEqual((roi.bbox_is_validated, roi.bbox_validated_by), (True, self.checker))
        self.assertFalse(ImageAsset.objects.get(pk=self.unnamed_image.pk).is_validated)   # not ticked
        self.assertFalse(ImageAsset.objects.get(pk=self.boxless.pk).is_validated)          # no box: cannot be

    def test_one_at_a_time_validators_cannot_post(self):
        one = get_user_model().objects.create_user("one", password="pw")
        AreaGrant.objects.create(user=one, area=areas.VALIDATE)
        self.client.force_login(one)
        self.assertEqual(self.client.post(reverse("bulk_validate"), {"image": [self.open_image.pk]}).status_code, 403)
        self.assertFalse(ImageAsset.objects.get(pk=self.open_image.pk).is_validated)


class BulkValidateLockTests(PageBehaviourCase):
    """Images actively open in Annotate cannot be bulk-validated — even when locked by the same user."""

    def setUp(self):
        super().setUp()
        self.checker = get_user_model().objects.create_user("lock_checker", password="pw")
        self.other = get_user_model().objects.create_user("alice_curator", password="pw")
        AreaGrant.objects.create(user=self.checker, area=areas.BULK_VALIDATE)
        self.client.force_login(self.checker)
        self.taxon = make_taxon(valid_species_id="L-1", scientific_name="Ips typographus")

        self.free_img = make_image()
        self.free_roi = make_beetle(image=self.free_img, bbox="unvalidated", taxon=self.taxon)

        self.other_locked_img = make_image()
        self.other_locked_roi = make_beetle(image=self.other_locked_img, bbox="unvalidated", taxon=self.taxon)
        ImageLock.objects.create(image_asset=self.other_locked_img, locked_by=self.other)

        self.self_locked_img = make_image()
        self.self_locked_roi = make_beetle(image=self.self_locked_img, bbox="unvalidated", taxon=self.taxon)
        ImageLock.objects.create(image_asset=self.self_locked_img, locked_by=self.checker)

        self.expired_lock_img = make_image()
        self.expired_lock_roi = make_beetle(image=self.expired_lock_img, bbox="unvalidated", taxon=self.taxon)
        stale = ImageLock.objects.create(image_asset=self.expired_lock_img, locked_by=self.other)
        ImageLock.objects.filter(pk=stale.pk).update(
            updated_at=timezone.now() - timedelta(minutes=ImageLock.LOCK_TIMEOUT_MINUTES + 2)
        )

    def listed(self, **params):
        page = self.client.get(reverse("bulk_validate"), params)
        return {str(i.pk) for i in page.context["page"].object_list}

    def test_get_marks_active_locks_for_other_and_self_but_not_expired(self):
        res = self.client.get(reverse("bulk_validate"))
        html = res.content.decode()
        self.assertIn("Open in Annotate (alice_curator)", html)
        self.assertIn("Open in Annotate (you)", html)
        self.assertEqual(html.count('data-testid="bulk-lock-badge"'), 2)
        self.assertEqual(html.count('data-locked="true"'), 2)

        by_pk = {img.pk: img for img in res.context["page"].object_list}
        self.assertFalse(by_pk[self.free_img.pk].is_locked)
        self.assertTrue(by_pk[self.other_locked_img.pk].is_locked)
        self.assertFalse(by_pk[self.other_locked_img.pk].locked_by_self)
        self.assertTrue(by_pk[self.self_locked_img.pk].is_locked)
        self.assertTrue(by_pk[self.self_locked_img.pk].locked_by_self)
        self.assertFalse(by_pk[self.expired_lock_img.pk].is_locked)

        # Disabled checkbox rendered for locked cards, enabled checkbox for unlocked/expired cards
        self.assertIn(f'value="{self.self_locked_img.pk}" class="bulk-pick h-4 w-4 rounded-sm border-gray-300" disabled', html)
        self.assertIn(f'value="{self.other_locked_img.pk}" class="bulk-pick h-4 w-4 rounded-sm border-gray-300" disabled', html)
        self.assertNotIn(f'value="{self.expired_lock_img.pk}" class="bulk-pick h-4 w-4 rounded-sm border-gray-300" disabled', html)

    def test_lock_status_filter(self):
        self.assertEqual(
            self.listed(lock_status="locked"),
            {str(self.other_locked_img.pk), str(self.self_locked_img.pk)},
        )
        self.assertEqual(
            self.listed(lock_status="available"),
            {str(self.free_img.pk), str(self.expired_lock_img.pk)},
        )

    def test_post_blocks_locked_by_other_and_by_same_user_while_allowing_expired(self):
        res = self.client.post(
            reverse("bulk_validate"),
            {
                "image": [
                    str(self.free_img.pk),
                    str(self.other_locked_img.pk),
                    str(self.self_locked_img.pk),
                    str(self.expired_lock_img.pk),
                ]
            },
        )
        self.assertRedirects(res, reverse("bulk_validate"), fetch_redirect_response=False)

        self.assertTrue(ImageAsset.objects.get(pk=self.free_img.pk).is_validated)
        self.assertTrue(ImageAsset.objects.get(pk=self.expired_lock_img.pk).is_validated)
        self.assertFalse(ImageAsset.objects.get(pk=self.other_locked_img.pk).is_validated)
        self.assertFalse(Beetles.objects.get(pk=self.other_locked_roi.pk).bbox_is_validated)
        self.assertFalse(ImageAsset.objects.get(pk=self.self_locked_img.pk).is_validated)
        self.assertFalse(Beetles.objects.get(pk=self.self_locked_roi.pk).bbox_is_validated)

        msgs = [str(m) for m in get_messages(res.wsgi_request)]
        self.assertTrue(any("Validated 2 images" in m for m in msgs), msgs)
        self.assertTrue(any("Skipped 2 images currently open in Annotate." in m for m in msgs), msgs)

    def test_post_only_self_locked_warns_without_nothing_selected_info(self):
        res = self.client.post(reverse("bulk_validate"), {"image": [str(self.self_locked_img.pk)]})
        self.assertFalse(ImageAsset.objects.get(pk=self.self_locked_img.pk).is_validated)
        msgs = [str(m) for m in get_messages(res.wsgi_request)]
        self.assertTrue(any("Skipped 1 image currently open in Annotate." in m for m in msgs), msgs)
        self.assertFalse(any("Nothing was selected" in m for m in msgs), msgs)


class BulkValidateFacetAndHardToValidateFilterTests(PageBehaviourCase):
    """ROI-oriented facet filters and the three hard-to-validate filters."""

    def setUp(self):
        super().setUp()
        self.checker = get_user_model().objects.create_user("filter_checker", password="pw")
        AreaGrant.objects.create(user=self.checker, area=areas.BULK_VALIDATE)
        self.client.force_login(self.checker)

        self.t_xyleborus = make_taxon(
            valid_species_id="F-1",
            subfamily="Scolytinae",
            tribe="Xyleborini",
            genus="Xyleborus",
            species="ferrugineus",
            scientific_name="Xyleborus ferrugineus",
        )
        self.t_platypus = make_taxon(
            valid_species_id="F-2",
            subfamily="Platypodinae",
            tribe="Platypodini",
            genus="Platypus",
            species="cylindrus",
            scientific_name="Platypus cylindrus",
        )

    def listed(self, params=None):
        page = self.client.get(reverse("bulk_validate"), params or {})
        return {str(i.pk) for i in page.context["page"].object_list}

    def test_roi_taxonomy_collection_and_image_detail_facets(self):
        img_a = make_image(image_institution="UF Forest Entomology", photographer="Jane Doe")
        make_beetle(
            image=img_a,
            bbox="unvalidated",
            taxon=self.t_xyleborus,
            collection_country="USA",
            specimen_sex="Female",
            specimen_type_status="Holotype",
            aspect="dorsal",
        )
        img_b = make_image(image_institution="Natural History Museum", photographer="John Smith")
        make_beetle(
            image=img_b,
            bbox="unvalidated",
            taxon=self.t_platypus,
            collection_country="Brazil",
            specimen_sex="Male",
            specimen_type_status="",
            aspect="lateral",
        )
        img_c = make_image(image_institution="", photographer="")
        make_beetle(image=img_c, bbox="unvalidated")

        self.assertEqual(self.listed({"subfamily": "Scolytinae"}), {str(img_a.pk)})
        self.assertEqual(self.listed({"tribe": "Platypodini"}), {str(img_b.pk)})
        self.assertEqual(self.listed({"genus": "Xyleborus"}), {str(img_a.pk)})
        self.assertEqual(self.listed({"species": "cylindrus"}), {str(img_b.pk)})
        self.assertEqual(self.listed({"country": ["USA", "Brazil"]}), {str(img_a.pk), str(img_b.pk)})
        self.assertEqual(self.listed({"sex": "Female"}), {str(img_a.pk)})
        self.assertEqual(self.listed({"type_status": "Holotype"}), {str(img_a.pk)})
        self.assertEqual(self.listed({"institution": "UF Forest Entomology"}), {str(img_a.pk)})
        self.assertEqual(self.listed({"institution": "None"}), {str(img_c.pk)})
        self.assertEqual(self.listed({"aspect": "lateral"}), {str(img_b.pk)})
        self.assertEqual(self.listed({"genus": "None"}), {str(img_c.pk)})

        # Active filter pills and Clear all render cleanly
        html = self.client.get(reverse("bulk_validate"), {"genus": "Xyleborus", "country": "USA"}).content.decode()
        self.assertIn('data-testid="bulk-active-filters"', html)
        self.assertIn("Genus: Xyleborus", html)
        self.assertIn("Country: USA", html)
        self.assertIn("Clear all", html)

    def test_specimen_conflict_filter(self):
        # Conflict across two images (case-insensitive trimmed specimen ID, other image already validated)
        img_conflict_cross = make_image()
        make_beetle(image=img_conflict_cross, bbox="unvalidated", taxon=self.t_xyleborus, depicts_specimen="SPEC-101")
        other_validated = make_image(is_validated=True)
        make_beetle(image=other_validated, bbox="validated", taxon=self.t_platypus, depicts_specimen=" spec-101 ")

        # Conflict within the same image
        img_conflict_same = make_image()
        make_beetle(image=img_conflict_same, bbox="unvalidated", taxon=self.t_xyleborus, depicts_specimen="SPEC-202")
        make_beetle(image=img_conflict_same, bbox="unvalidated", taxon=self.t_platypus, depicts_specimen="SPEC-202")

        # Same specimen, same species -> NOT a conflict
        img_consistent_1 = make_image()
        make_beetle(image=img_consistent_1, bbox="unvalidated", taxon=self.t_xyleborus, depicts_specimen="SPEC-303")
        img_consistent_2 = make_image()
        make_beetle(image=img_consistent_2, bbox="unvalidated", taxon=self.t_xyleborus, depicts_specimen="spec-303")

        # Soft-deleted conflicting ROI -> NOT a conflict
        img_deleted_other = make_image()
        make_beetle(image=img_deleted_other, bbox="unvalidated", taxon=self.t_xyleborus, depicts_specimen="SPEC-404")
        make_beetle(
            image=make_image(),
            bbox="unvalidated",
            taxon=self.t_platypus,
            depicts_specimen="SPEC-404",
            is_deleted=True,
        )

        # Unnamed ROI on a conflicting specimen -> NOT matched (must have non-empty depicts_valid_name_id)
        img_unnamed_on_conflict = make_image()
        make_beetle(image=img_unnamed_on_conflict, bbox="unvalidated", depicts_specimen="SPEC-101")

        # Blank specimen ID -> NOT matched
        img_blank_spec = make_image()
        make_beetle(image=img_blank_spec, bbox="unvalidated", taxon=self.t_xyleborus, depicts_specimen="   ")

        self.assertEqual(
            self.listed({"specimen_conflict": "1"}),
            {str(img_conflict_cross.pk), str(img_conflict_same.pk)},
        )

    def test_overlapping_rois_filter(self):
        # Exact boundary IoU = 0.50: [0.0, 0.3] x [0.0, 0.2] and [0.1, 0.4] x [0.0, 0.2] -> inter=0.04, union=0.08
        img_exact_half = make_image()
        make_beetle(image=img_exact_half, bbox_is_validated=False, bbox_x=0.0, bbox_y=0.0, bbox_width=0.3, bbox_height=0.2)
        make_beetle(image=img_exact_half, bbox_is_validated=False, bbox_x=0.1, bbox_y=0.0, bbox_width=0.3, bbox_height=0.2)

        # High overlap IoU = 1.0 (duplicate box)
        img_heavy = make_image()
        make_beetle(image=img_heavy, bbox_is_validated=False, bbox_x=0.2, bbox_y=0.2, bbox_width=0.4, bbox_height=0.4)
        make_beetle(image=img_heavy, bbox_is_validated=False, bbox_x=0.2, bbox_y=0.2, bbox_width=0.4, bbox_height=0.4)

        # Light overlap IoU = 0.20 (< 0.50): [0.0, 0.3] & [0.2, 0.5], height 0.2 -> inter=0.02, union=0.10
        img_light = make_image()
        make_beetle(image=img_light, bbox_is_validated=False, bbox_x=0.0, bbox_y=0.0, bbox_width=0.3, bbox_height=0.2)
        make_beetle(image=img_light, bbox_is_validated=False, bbox_x=0.2, bbox_y=0.0, bbox_width=0.3, bbox_height=0.2)

        # Non-overlapping boxes
        img_disjoint = make_image()
        make_beetle(image=img_disjoint, bbox_is_validated=False, bbox_x=0.0, bbox_y=0.0, bbox_width=0.2, bbox_height=0.2)
        make_beetle(image=img_disjoint, bbox_is_validated=False, bbox_x=0.5, bbox_y=0.5, bbox_width=0.2, bbox_height=0.2)

        # Single box only -> never overlaps itself
        img_single = make_image()
        make_beetle(image=img_single, bbox_is_validated=False, bbox_x=0.1, bbox_y=0.1, bbox_width=0.3, bbox_height=0.3)

        # Overlapping soft-deleted ROI -> ignored
        img_deleted_overlap = make_image()
        make_beetle(image=img_deleted_overlap, bbox_is_validated=False, bbox_x=0.1, bbox_y=0.1, bbox_width=0.3, bbox_height=0.3)
        make_beetle(
            image=img_deleted_overlap,
            bbox_is_validated=False,
            bbox_x=0.1,
            bbox_y=0.1,
            bbox_width=0.3,
            bbox_height=0.3,
            is_deleted=True,
        )

        self.assertEqual(
            self.listed({"overlapping_rois": "1"}),
            {str(img_exact_half.pk), str(img_heavy.pk)},
        )

    def test_low_ai_confidence_filter(self):
        # Single boxed ROI with confidence 0.55 (< 0.70) -> matches default, NOT < 0.50
        img_mid_low = make_image()
        r_mid = make_beetle(image=img_mid_low, bbox="unvalidated", taxon=self.t_xyleborus)
        ModelPrediction.objects.create(roi=r_mid, valid_species_id="F-1", confidence=0.55, model_name="m1")

        # Single boxed ROI with very low confidence 0.40 (< 0.50) -> matches both 0.70 and 0.50
        img_very_low = make_image()
        r_vlow = make_beetle(image=img_very_low, bbox="unvalidated", taxon=self.t_xyleborus)
        ModelPrediction.objects.create(roi=r_vlow, valid_species_id="F-1", confidence=0.40, model_name="m1")

        # ROI with two model predictions (0.35 and 0.88): best prediction is 0.88 >= 0.70 -> NOT matched
        img_mixed_models = make_image()
        r_mixed = make_beetle(image=img_mixed_models, bbox="unvalidated", taxon=self.t_xyleborus)
        ModelPrediction.objects.create(roi=r_mixed, valid_species_id="F-1", confidence=0.35, model_name="m1")
        ModelPrediction.objects.create(roi=r_mixed, valid_species_id="F-1", confidence=0.88, model_name="m2")

        # Boundary 0.70 -> NOT < 0.70
        img_boundary = make_image()
        r_bound = make_beetle(image=img_boundary, bbox="unvalidated", taxon=self.t_xyleborus)
        ModelPrediction.objects.create(roi=r_bound, valid_species_id="F-1", confidence=0.70, model_name="m1")

        # Image with two boxed ROIs: one 0.95, one 0.62 -> matches (has a boxed ROI with best < 0.70)
        img_two_rois = make_image()
        r_hi = make_beetle(image=img_two_rois, bbox="unvalidated", taxon=self.t_xyleborus)
        r_lo = make_beetle(image=img_two_rois, bbox="unvalidated", taxon=self.t_platypus)
        ModelPrediction.objects.create(roi=r_hi, valid_species_id="F-1", confidence=0.95, model_name="m1")
        ModelPrediction.objects.create(roi=r_lo, valid_species_id="F-2", confidence=0.62, model_name="m1")

        # No predictions -> NOT matched
        img_no_pred = make_image()
        make_beetle(image=img_no_pred, bbox="unvalidated", taxon=self.t_xyleborus)

        # Unboxed ROI with 0.20 alongside high-confidence boxed ROI 0.95 -> NOT matched
        img_unboxed_low = make_image()
        r_boxed_hi = make_beetle(image=img_unboxed_low, bbox="unvalidated", taxon=self.t_xyleborus)
        r_unboxed_lo = make_beetle(image=img_unboxed_low, bbox=None, taxon=self.t_platypus)
        ModelPrediction.objects.create(roi=r_boxed_hi, valid_species_id="F-1", confidence=0.95, model_name="m1")
        ModelPrediction.objects.create(roi=r_unboxed_lo, valid_species_id="F-2", confidence=0.20, model_name="m1")

        self.assertEqual(
            self.listed({"low_ai_confidence": "1"}),
            {str(img_mid_low.pk), str(img_very_low.pk), str(img_two_rois.pk)},
        )
        self.assertEqual(
            self.listed({"low_ai_confidence": "1", "ai_max_conf": "0.50"}),
            {str(img_very_low.pk)},
        )

        # Verify card displays Lowest AI 62% for multi-ROI card
        html = self.client.get(reverse("bulk_validate"), {"low_ai_confidence": "1"}).content.decode()
        self.assertIn("Lowest AI 62%", html)

    def test_from_ai_filter_matches_ai_institution_and_classifier_path(self):
        # 1. Standard AI page upload (both classifier/ path and AI page institution)
        img_ai_both = make_image(
            full_path_at_import="classifier/0123456789abcdef/beetle1.jpg",
            image_institution=AI_PAGE_INSTITUTION,
        )
        make_beetle(image=img_ai_both, bbox="unvalidated", taxon=self.t_xyleborus)

        # 2. AI page upload whose institution was later edited by a curator (still has classifier/ path)
        img_ai_edited_inst = make_image(
            full_path_at_import="classifier/fedcba9876543210/beetle2.jpg",
            image_institution="UF Forest Entomology",
        )
        make_beetle(image=img_ai_edited_inst, bbox="unvalidated", taxon=self.t_xyleborus)

        # 3. AI page institution without classifier/ path
        img_ai_inst_only = make_image(
            full_path_at_import="uploads/manual.jpg",
            image_institution=AI_PAGE_INSTITUTION,
        )
        make_beetle(image=img_ai_inst_only, bbox="unvalidated", taxon=self.t_platypus)

        # 4. Regular non-AI unvalidated image -> excluded when from_ai is active
        img_regular = make_image(
            full_path_at_import="uploads/regular.jpg",
            image_institution="Natural History Museum",
        )
        make_beetle(image=img_regular, bbox="unvalidated", taxon=self.t_platypus)

        # 5. Validated AI image & boxless AI image -> never listed in Multi-validate
        img_ai_validated = make_image(
            full_path_at_import="classifier/aaaaaaaaaaaaaaaa/done.jpg",
            image_institution=AI_PAGE_INSTITUTION,
            is_validated=True,
        )
        make_beetle(image=img_ai_validated, bbox="validated", taxon=self.t_xyleborus)
        img_ai_boxless = make_image(
            full_path_at_import="classifier/bbbbbbbbbbbbbbbb/nobox.jpg",
            image_institution=AI_PAGE_INSTITUTION,
        )
        make_beetle(image=img_ai_boxless, bbox=None, taxon=self.t_xyleborus)

        all_expected = {str(img_ai_both.pk), str(img_ai_edited_inst.pk), str(img_ai_inst_only.pk), str(img_regular.pk)}
        ai_expected = {str(img_ai_both.pk), str(img_ai_edited_inst.pk), str(img_ai_inst_only.pk)}

        # Default (unfiltered) view shows control and all 4 unvalidated boxed images
        default_res = self.client.get(reverse("bulk_validate"))
        default_html = default_res.content.decode()
        self.assertEqual({str(i.pk) for i in default_res.context["page"].object_list}, all_expected)
        self.assertFalse(default_res.context["from_ai"])
        self.assertEqual(default_res.context["active_filter_count"], 0)
        self.assertFalse(default_res.context["has_active_filters"])
        self.assertIn('data-testid="filter-from-ai"', default_html)
        self.assertIn('name="from_ai"', default_html)
        self.assertIn("Added via AI identification", default_html)
        self.assertNotIn('data-testid="bulk-active-filters"', default_html)

        # Filtered with from_ai=1 (as well as Yes / true) returns only AI identification images
        for truthy in ("1", "Yes", "true"):
            with self.subTest(from_ai=truthy):
                self.assertEqual(self.listed({"from_ai": truthy}), ai_expected)

        # Active filter pill, filter count, and checked/active state reflect from_ai=1
        filtered_res = self.client.get(reverse("bulk_validate"), {"from_ai": "1"})
        filtered_html = filtered_res.content.decode()
        self.assertTrue(filtered_res.context["from_ai"])
        self.assertEqual(filtered_res.context["active_filter_count"], 1)
        self.assertTrue(filtered_res.context["has_active_filters"])
        self.assertIn('class="bv-htv-chip is-active" data-testid="filter-from-ai"', filtered_html)
        self.assertIn('data-testid="bulk-active-filters"', filtered_html)
        active_pills_section = filtered_html[
            filtered_html.index('data-testid="bulk-active-filters"'):
            filtered_html.index("Clear all", filtered_html.index('data-testid="bulk-active-filters"'))
        ]
        self.assertIn("Added via AI identification", active_pills_section)
        self.assertIn('href="?"', active_pills_section)
        self.assertIn(f'name="next" value="{reverse("bulk_validate")}?from_ai=1"', filtered_html)

        # Clearing the filter (omitting from_ai or setting from_ai=0) restores normal results
        self.assertEqual(self.listed({"from_ai": "0"}), all_expected)
        self.assertEqual(self.listed(), all_expected)

        # POST validation preserves from_ai=1 in the redirect URL
        next_url = f"{reverse('bulk_validate')}?from_ai=1"
        post_res = self.client.post(reverse("bulk_validate"), {"image": [str(img_ai_both.pk)], "next": next_url})
        self.assertRedirects(post_res, next_url, fetch_redirect_response=False)
        self.assertTrue(ImageAsset.objects.get(pk=img_ai_both.pk).is_validated)
        self.assertEqual(self.listed({"from_ai": "1"}), {str(img_ai_edited_inst.pk), str(img_ai_inst_only.pk)})
