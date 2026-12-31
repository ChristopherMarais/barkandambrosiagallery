"""Multi-validate: unvalidated images with boxes, lock enforcement, ROI filters, sorting, overlap, and ROI detail modal."""
from datetime import date, timedelta
import uuid

from django.contrib.auth import get_user_model
from django.contrib.messages import get_messages
from django.urls import reverse
from django.utils import timezone

from beetlesgallery.beetles_app import areas, bulk_validate, site_sections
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
        self.roi = make_beetle(image=self.open_image, bbox="unvalidated", taxon=self.taxon, aspect="dorsal")
        self.unnamed_image = make_image()
        unnamed_roi = make_beetle(image=self.unnamed_image, bbox="unvalidated", aspect="dorsal")
        ModelPrediction.objects.create(
            roi=unnamed_roi, valid_species_id="1733", taxon=self.taxon, confidence=0.80, model_name="ibbi",
        )
        self.boxless = make_image()
        make_beetle(image=self.boxless)
        self.done = make_image(is_validated=True)
        make_beetle(image=self.done, bbox="validated", aspect="dorsal")

    def listed(self, **params):
        page = self.client.get(reverse("bulk_validate"), {**params, "partial": "1"}, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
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

    def test_it_lists_unvalidated_images_with_boxes_and_edit_details_actions(self):
        # Unnamed ROI (even with an AI prediction) is strictly excluded from Multi-validate
        self.assertEqual(self.listed(), {str(self.open_image.pk)})
        page = self.client.get(reverse("bulk_validate"), {"ssr": "1"}).content.decode()
        self.assertIn("Xyleborus affinis", page)
        self.assertIn('data-testid="bulk-details-btn"', page)
        self.assertIn(f'href="{reverse("beetle_detail", args=[self.roi.pk])}"', page)
        self.assertNotIn("bulk-roi-detail-modal", page)
        self.assertNotIn(f"?image={self.open_image.pk}", page)
        AreaGrant.objects.create(user=self.checker, area=areas.BOXES)
        page_with_boxes = self.client.get(reverse("bulk_validate"), {"ssr": "1"}).content.decode()
        cards_start = page_with_boxes.index('id="bulk-form"')
        cards_html = page_with_boxes[cards_start:page_with_boxes.index("</form>", cards_start)]
        self.assertIn(f"?image={self.open_image.pk}", cards_html)
        self.assertIn(">Edit</a>", cards_html)
        self.assertNotIn(">Annotate</a>", cards_html)
        self.assertNotIn(">Open</a>", cards_html)

    def test_card_shows_top_left_checkbox_and_titled_metadata_rows(self):
        long_taxon = make_taxon(
            valid_species_id="9991",
            scientific_name="Cryptocarenus diadematus subspecies longissimus",
        )
        img = make_image(image_width=1200, image_height=800, image_institution="UF", photographer="Dr. Jane")
        roi = make_beetle(
            image=img,
            bbox="unvalidated",
            taxon=long_taxon,
            depicts_specimen="UF-42",
            collection_country="Costa Rica",
            aspect="dorsal",
            label_source=Beetles.LabelSource.EXPERT,
        )
        ModelPrediction.objects.create(roi=roi, valid_species_id="9991", taxon=long_taxon, confidence=0.64, model_name="ibbi")

        res = self.client.get(reverse("bulk_validate"), {"q": "longissimus", "partial": "1"}, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        page = res.content.decode()
        # Checkbox sits in top-left thumbnail badge, ahead of ROI title and titled metadata dl
        pick_at = page.index('class="bv-pick-badge"')
        rois_at = page.index('data-testid="bulk-rois"')
        caption_at = page.index('data-testid="bulk-caption"')
        self.assertLess(pick_at, rois_at)
        self.assertLess(rois_at, caption_at)
        # Full species name wraps cleanly (no truncate) and is shown once, not duplicated
        self.assertIn("bv-species wrap-break-word", page)
        self.assertEqual(page.count("<i>Cryptocarenus diadematus subspecies longissimus</i>"), 1)
        # Explicitly titled metadata rows (never cryptic "AI 64%" or floating tier pills)
        self.assertIn("<dt>ROIs</dt>", page)
        self.assertIn("<dt>AI confidence</dt>", page)
        self.assertIn("64%", page)
        self.assertNotIn("AI 64%", page)
        self.assertIn("<dt>Specimen ID</dt>", page)
        self.assertIn("UF-42", page)
        self.assertIn("<dt>Institution</dt>", page)
        self.assertIn("UF", page)
        self.assertIn("<dt>Photographer</dt>", page)
        self.assertIn("Dr. Jane", page)
        self.assertIn("<dt>Country</dt>", page)
        self.assertIn("Costa Rica", page)
        self.assertIn("<dt>ID tier</dt>", page)
        self.assertIn("Expert ID", page)

        card_img = res.context["page"].object_list[0]
        self.assertEqual(card_img.species_summary, "Cryptocarenus diadematus subspecies longissimus")
        self.assertEqual(card_img.specimen_summary, "UF-42")
        self.assertEqual(card_img.country_summary, "Costa Rica")
        self.assertEqual(card_img.aspect_summary, "dorsal")
        self.assertEqual(card_img.label_source_summary, "Expert ID")
        self.assertIsNone(card_img.max_box_overlap_pct)
        self.assertFalse(card_img.has_heavy_overlap)

    def test_unrecorded_id_tier_sets_not_recorded_on_object(self):
        res = self.client.get(reverse("bulk_validate"), {"partial": "1"}, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        by_pk = {img.pk: img for img in res.context["page"].object_list}
        self.assertEqual(by_pk[self.open_image.pk].label_source_summary, "Not recorded")
        self.assertEqual(by_pk[self.open_image.pk].species_summary, "Xyleborus affinis")
        self.assertNotIn(self.unnamed_image.pk, by_pk)

    def test_filters(self):
        self.assertEqual(self.listed(named="1"), {str(self.open_image.pk)})
        self.assertEqual(self.listed(q="affinis"), {str(self.open_image.pk)})
        Beetles.objects.filter(pk=self.roi.pk).update(label_source="external")   # a source both before and after #464
        self.assertEqual(self.listed(source="external"), {str(self.open_image.pk)})

    def test_drawer_holds_all_filters_without_auto_submit_and_hooks_loading_overlay(self):
        html = self.client.get(reverse("bulk_validate")).content.decode()
        self.assertNotIn('data-testid="hard-to-validate"', html)
        self.assertNotIn("specimen_conflict", html)
        self.assertNotIn("Conflicting species on same specimen", html)
        self.assertIn('id="bulk-filters-panel"', html)
        self.assertNotIn('onchange="this.form.submit()"', html)
        panel_start = html.index('id="bulk-filters-panel"')
        panel_end = html.index('</form>', panel_start)
        panel_html = html[panel_start:panel_end]
        for expected in (
            'name="roi_filter"',
            'name="upload_source"',
            'name="lock_status"',
            'name="source"',
            'name="type_status"',
            'name="aspect"',
            'name="photographer"',
        ):
            self.assertIn(expected, panel_html)
        for removed in (
            'name="overlapping_rois"',
            'name="low_ai_confidence"',
            'name="ai_max_conf"',
            'name="from_ai"',
            'name="named"',
            'name="types"',
        ):
            self.assertNotIn(removed, panel_html)
        self.assertIn("window.showPageLoading", html)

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
        self.free_roi = make_beetle(image=self.free_img, bbox="unvalidated", taxon=self.taxon, aspect="dorsal")

        self.other_locked_img = make_image()
        self.other_locked_roi = make_beetle(image=self.other_locked_img, bbox="unvalidated", taxon=self.taxon, aspect="dorsal")
        ImageLock.objects.create(image_asset=self.other_locked_img, locked_by=self.other)

        self.self_locked_img = make_image()
        self.self_locked_roi = make_beetle(image=self.self_locked_img, bbox="unvalidated", taxon=self.taxon, aspect="dorsal")
        ImageLock.objects.create(image_asset=self.self_locked_img, locked_by=self.checker)

        self.expired_lock_img = make_image()
        self.expired_lock_roi = make_beetle(image=self.expired_lock_img, bbox="unvalidated", taxon=self.taxon, aspect="dorsal")
        stale = ImageLock.objects.create(image_asset=self.expired_lock_img, locked_by=self.other)
        ImageLock.objects.filter(pk=stale.pk).update(
            updated_at=timezone.now() - timedelta(minutes=ImageLock.LOCK_TIMEOUT_MINUTES + 2)
        )

    def listed(self, **params):
        page = self.client.get(reverse("bulk_validate"), {**params, "partial": "1"}, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        return {str(i.pk) for i in page.context["page"].object_list}

    def test_get_marks_active_locks_for_other_and_self_but_not_expired(self):
        res = self.client.get(reverse("bulk_validate"), {"partial": "1"}, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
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


class BulkValidateFacetOverlapAISortTests(PageBehaviourCase):
    """ROI-oriented facet filters, AI-upload filter, fast overlap & low-AI filters, and sorting."""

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
        self.t_ips = make_taxon(
            valid_species_id="F-3",
            subfamily="Scolytinae",
            tribe="Ipini",
            genus="Ips",
            species="typographus",
            scientific_name="Ips typographus",
        )

    def listed(self, params=None):
        query = dict(params or {})
        query["partial"] = "1"
        page = self.client.get(reverse("bulk_validate"), query, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        return {str(i.pk) for i in page.context["page"].object_list}

    def listed_order(self, params=None):
        query = dict(params or {})
        query["partial"] = "1"
        page = self.client.get(reverse("bulk_validate"), query, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        return [str(i.pk) for i in page.context["page"].object_list]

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
        t_no_genus = make_taxon(
            valid_species_id="F-4",
            subfamily="Scolytinae",
            tribe="",
            genus="",
            species="",
            scientific_name="Scolytinae sp.",
        )
        make_beetle(image=img_c, bbox="unvalidated", taxon=t_no_genus, aspect="ventral")

        self.assertEqual(self.listed({"subfamily": "Scolytinae"}), {str(img_a.pk), str(img_c.pk)})
        self.assertEqual(self.listed({"tribe": "Platypodini"}), {str(img_b.pk)})
        self.assertEqual(self.listed({"genus": "Xyleborus"}), {str(img_a.pk)})
        self.assertEqual(self.listed({"species": "cylindrus"}), {str(img_b.pk)})
        self.assertEqual(self.listed({"country": ["USA", "Brazil"]}), {str(img_a.pk), str(img_b.pk)})
        self.assertEqual(self.listed({"sex": "Female"}), {str(img_a.pk)})
        self.assertEqual(self.listed({"type_status": "Holotype"}), {str(img_a.pk)})
        self.assertEqual(self.listed({"institution": "UF Forest Entomology"}), {str(img_a.pk)})
        self.assertEqual(self.listed({"institution": "None"}), {str(img_c.pk)})
        self.assertEqual(self.listed({"aspect": "lateral"}), {str(img_b.pk)})
        self.assertEqual(self.listed({"aspect": "Lateral"}), {str(img_b.pk)})
        self.assertEqual(self.listed({"genus": "None"}), {str(img_c.pk)})

        # Active filter pills and Clear all render cleanly
        html = self.client.get(reverse("bulk_validate"), {"genus": "Xyleborus", "country": "USA"}).content.decode()
        self.assertIn('data-testid="bulk-active-filters"', html)
        self.assertIn("Genus: Xyleborus", html)
        self.assertIn("Country: USA", html)
        self.assertIn("Clear all", html)

    def test_specimen_conflict_removed_and_from_ai_filter_works(self):
        self.assertFalse(hasattr(bulk_validate, "_conflicting_specimen_rois"))

        img_ai_path = make_image(full_path_at_import="classifier/abc123/beetle.jpg", image_institution="UF")
        make_beetle(image=img_ai_path, bbox="unvalidated", taxon=self.t_xyleborus, aspect="dorsal")

        img_ai_inst = make_image(full_path_at_import="imports/legacy.jpg", image_institution=AI_PAGE_INSTITUTION)
        make_beetle(image=img_ai_inst, bbox="unvalidated", taxon=self.t_platypus, aspect="dorsal")

        img_regular = make_image(full_path_at_import="uploads/regular.jpg", image_institution="UF")
        make_beetle(image=img_regular, bbox="unvalidated", taxon=self.t_ips, aspect="dorsal")

        img_misleading = make_image(full_path_at_import="archive/classifier/nope.jpg", image_institution="BYU")
        make_beetle(image=img_misleading, bbox="unvalidated", taxon=self.t_ips, aspect="dorsal")

        self.assertEqual(
            self.listed({"from_ai": "1"}),
            {str(img_ai_path.pk), str(img_ai_inst.pk)},
        )
        self.assertEqual(
            self.listed({"upload_source": "only"}),
            {str(img_ai_path.pk), str(img_ai_inst.pk)},
        )
        self.assertEqual(
            self.listed({"upload_source": "exclude"}),
            {str(img_regular.pk), str(img_misleading.pk)},
        )
        self.assertEqual(
            self.listed({"from_ai": "0"}),
            {str(img_regular.pk), str(img_misleading.pk)},
        )
        res = self.client.get(reverse("bulk_validate"), {"from_ai": "1"})
        self.assertEqual(res.context["active_filter_count"], 1)
        self.assertIn("Upload source: Only AI identification", res.content.decode())

    def test_overlapping_rois_filter_and_per_card_overlap_percentage(self):
        # Exact boundary IoU = 0.50: [0.0, 0.3] x [0.0, 0.2] and [0.1, 0.4] x [0.0, 0.2] -> inter=0.04, union=0.08
        img_exact_half = make_image()
        make_beetle(image=img_exact_half, taxon=self.t_xyleborus, aspect="dorsal", bbox_is_validated=False, bbox_x=0.0, bbox_y=0.0, bbox_width=0.3, bbox_height=0.2)
        make_beetle(image=img_exact_half, taxon=self.t_xyleborus, aspect="dorsal", bbox_is_validated=False, bbox_x=0.1, bbox_y=0.0, bbox_width=0.3, bbox_height=0.2)

        # High overlap IoU = 1.0 (duplicate box)
        img_heavy = make_image()
        make_beetle(image=img_heavy, taxon=self.t_xyleborus, aspect="dorsal", bbox_is_validated=False, bbox_x=0.2, bbox_y=0.2, bbox_width=0.4, bbox_height=0.4)
        make_beetle(image=img_heavy, taxon=self.t_xyleborus, aspect="dorsal", bbox_is_validated=False, bbox_x=0.2, bbox_y=0.2, bbox_width=0.4, bbox_height=0.4)

        # Light overlap IoU = 0.20 (< 0.50): [0.0, 0.3] & [0.2, 0.5], height 0.2 -> inter=0.02, union=0.10
        img_light = make_image()
        make_beetle(image=img_light, taxon=self.t_xyleborus, aspect="dorsal", bbox_is_validated=False, bbox_x=0.0, bbox_y=0.0, bbox_width=0.3, bbox_height=0.2)
        make_beetle(image=img_light, taxon=self.t_xyleborus, aspect="dorsal", bbox_is_validated=False, bbox_x=0.2, bbox_y=0.0, bbox_width=0.3, bbox_height=0.2)

        # Non-overlapping boxes
        img_disjoint = make_image()
        make_beetle(image=img_disjoint, taxon=self.t_xyleborus, aspect="dorsal", bbox_is_validated=False, bbox_x=0.0, bbox_y=0.0, bbox_width=0.2, bbox_height=0.2)
        make_beetle(image=img_disjoint, taxon=self.t_xyleborus, aspect="dorsal", bbox_is_validated=False, bbox_x=0.5, bbox_y=0.5, bbox_width=0.2, bbox_height=0.2)

        # Single box only -> never overlaps itself
        img_single = make_image()
        make_beetle(image=img_single, taxon=self.t_xyleborus, aspect="dorsal", bbox_is_validated=False, bbox_x=0.1, bbox_y=0.1, bbox_width=0.3, bbox_height=0.3)

        # Overlapping soft-deleted ROI -> ignored
        img_deleted_overlap = make_image()
        make_beetle(image=img_deleted_overlap, taxon=self.t_xyleborus, aspect="dorsal", bbox_is_validated=False, bbox_x=0.1, bbox_y=0.1, bbox_width=0.3, bbox_height=0.3)
        make_beetle(
            image=img_deleted_overlap,
            taxon=self.t_xyleborus,
            aspect="dorsal",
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

        # Per-card overlap metadata calculated with 0 extra queries
        res = self.client.get(reverse("bulk_validate"), {"partial": "1"}, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        by_pk = {img.pk: img for img in res.context["page"].object_list}
        self.assertEqual(by_pk[img_exact_half.pk].max_box_overlap_pct, 50)
        self.assertTrue(by_pk[img_exact_half.pk].has_heavy_overlap)
        self.assertEqual(by_pk[img_heavy.pk].max_box_overlap_pct, 100)
        self.assertTrue(by_pk[img_heavy.pk].has_heavy_overlap)
        self.assertEqual(by_pk[img_light.pk].max_box_overlap_pct, 20)
        self.assertFalse(by_pk[img_light.pk].has_heavy_overlap)
        self.assertIsNone(by_pk[img_disjoint.pk].max_box_overlap_pct)
        self.assertIsNone(by_pk[img_single.pk].max_box_overlap_pct)
        self.assertIsNone(by_pk[img_deleted_overlap.pk].max_box_overlap_pct)

        html = res.content.decode()
        self.assertIn("<dt>Box overlap</dt>", html)
        self.assertIn("50% overlap", html)
        self.assertIn("100% overlap", html)
        self.assertIn("20% overlap", html)

    def test_low_ai_confidence_filter(self):
        # Single boxed ROI with confidence 0.55 (< 0.70) -> matches default, NOT < 0.50
        img_mid_low = make_image()
        r_mid = make_beetle(image=img_mid_low, bbox="unvalidated", taxon=self.t_xyleborus, aspect="dorsal")
        ModelPrediction.objects.create(roi=r_mid, valid_species_id="F-1", confidence=0.55, model_name="m1")

        # Single boxed ROI with very low confidence 0.40 (< 0.50) -> matches both 0.70 and 0.50
        img_very_low = make_image()
        r_vlow = make_beetle(image=img_very_low, bbox="unvalidated", taxon=self.t_xyleborus, aspect="dorsal")
        ModelPrediction.objects.create(roi=r_vlow, valid_species_id="F-1", confidence=0.40, model_name="m1")

        # ROI with two model predictions (0.35 and 0.88): best prediction is 0.88 >= 0.70 -> NOT matched
        img_mixed_models = make_image()
        r_mixed = make_beetle(image=img_mixed_models, bbox="unvalidated", taxon=self.t_xyleborus, aspect="dorsal")
        ModelPrediction.objects.create(roi=r_mixed, valid_species_id="F-1", confidence=0.35, model_name="m1")
        ModelPrediction.objects.create(roi=r_mixed, valid_species_id="F-1", confidence=0.88, model_name="m2")

        # Boundary 0.70 -> NOT < 0.70
        img_boundary = make_image()
        r_bound = make_beetle(image=img_boundary, bbox="unvalidated", taxon=self.t_xyleborus, aspect="dorsal")
        ModelPrediction.objects.create(roi=r_bound, valid_species_id="F-1", confidence=0.70, model_name="m1")

        # Image with two boxed ROIs: one 0.95, one 0.62 -> matches (has a boxed ROI with best < 0.70)
        img_two_rois = make_image()
        r_hi = make_beetle(image=img_two_rois, bbox="unvalidated", taxon=self.t_xyleborus, aspect="dorsal")
        r_lo = make_beetle(image=img_two_rois, bbox="unvalidated", taxon=self.t_platypus, aspect="lateral")
        ModelPrediction.objects.create(roi=r_hi, valid_species_id="F-1", confidence=0.95, model_name="m1")
        ModelPrediction.objects.create(roi=r_lo, valid_species_id="F-2", confidence=0.62, model_name="m1")

        # No predictions -> NOT matched
        img_no_pred = make_image()
        make_beetle(image=img_no_pred, bbox="unvalidated", taxon=self.t_xyleborus, aspect="dorsal")

        # Unboxed ROI with 0.20 alongside high-confidence boxed ROI 0.95 -> NOT matched
        img_unboxed_low = make_image()
        r_boxed_hi = make_beetle(image=img_unboxed_low, bbox="unvalidated", taxon=self.t_xyleborus, aspect="dorsal")
        r_unboxed_lo = make_beetle(image=img_unboxed_low, bbox=None, taxon=self.t_platypus)
        ModelPrediction.objects.create(roi=r_boxed_hi, valid_species_id="F-1", confidence=0.95, model_name="m1")
        ModelPrediction.objects.create(roi=r_unboxed_lo, valid_species_id="F-2", confidence=0.20, model_name="m1")

        self.assertEqual(
            {str(i.pk) for i in bulk_validate.unvalidated_images(low_ai_confidence=True)},
            {str(img_mid_low.pk), str(img_very_low.pk), str(img_two_rois.pk)},
        )
        self.assertEqual(
            {str(i.pk) for i in bulk_validate.unvalidated_images(low_ai_confidence=True, ai_max_conf=0.50)},
            {str(img_very_low.pk)},
        )

        # Verify card displays explicit "AI confidence" row with lowest percentage across ROIs
        html = self.client.get(
            reverse("bulk_validate"),
            {"sort": "ai_conf_asc", "partial": "1"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        ).content.decode()
        self.assertIn("<dt>AI confidence</dt>", html)
        self.assertIn("62% (lowest of 2)", html)
        self.assertNotIn("Lowest AI 62%", html)

    def test_sorting_suite(self):
        base_time = timezone.now() - timedelta(days=5)
        t_zed = make_taxon(valid_species_id="F-ZED", scientific_name="Zyloborus zed")

        # img1: oldest, filename c_file.jpg, 3 boxes, Xyleborus ferrugineus, AI best = 0.85 (multi-model 0.30 & 0.85)
        img1 = make_image(full_path_at_import="uploads/c_file.jpg")
        ImageAsset.objects.filter(pk=img1.pk).update(created_at=base_time + timedelta(hours=1))
        r1a = make_beetle(image=img1, bbox="unvalidated", taxon=self.t_xyleborus, aspect="dorsal")
        make_beetle(image=img1, bbox="unvalidated", taxon=self.t_xyleborus, aspect="dorsal")
        make_beetle(image=img1, bbox="unvalidated", taxon=self.t_xyleborus, aspect="dorsal")
        ModelPrediction.objects.create(roi=r1a, valid_species_id="F-1", confidence=0.30, model_name="m1")
        ModelPrediction.objects.create(roi=r1a, valid_species_id="F-1", confidence=0.85, model_name="m2")

        # img2: middle, filename a_file.jpg, 1 box, Ips typographus, AI = 0.42
        img2 = make_image(full_path_at_import="uploads/a_file.jpg")
        ImageAsset.objects.filter(pk=img2.pk).update(created_at=base_time + timedelta(hours=2))
        r2 = make_beetle(image=img2, bbox="unvalidated", taxon=self.t_ips, aspect="dorsal")
        ModelPrediction.objects.create(roi=r2, valid_species_id="F-3", confidence=0.42, model_name="m1")

        # img3: newer, filename b_file.jpg, 2 boxes, Platypus cylindrus, NO AI prediction
        img3 = make_image(full_path_at_import="uploads/b_file.jpg")
        ImageAsset.objects.filter(pk=img3.pk).update(created_at=base_time + timedelta(hours=3))
        make_beetle(image=img3, bbox="unvalidated", taxon=self.t_platypus, aspect="lateral")
        make_beetle(image=img3, bbox="unvalidated", taxon=self.t_platypus, aspect="lateral")

        # img4: newest, filename d_file.jpg, 1 box, Zyloborus zed, AI = 0.96
        img4 = make_image(full_path_at_import="uploads/d_file.jpg")
        ImageAsset.objects.filter(pk=img4.pk).update(created_at=base_time + timedelta(hours=4))
        r4 = make_beetle(image=img4, bbox="unvalidated", taxon=t_zed, aspect="dorsal")
        ModelPrediction.objects.create(roi=r4, valid_species_id="F-ZED", confidence=0.96, model_name="m1")

        p1, p2, p3, p4 = str(img1.pk), str(img2.pk), str(img3.pk), str(img4.pk)

        self.assertEqual(self.listed_order(), [p4, p3, p2, p1])
        self.assertEqual(self.listed_order({"sort": "newest"}), [p4, p3, p2, p1])
        self.assertEqual(self.listed_order({"sort": "oldest"}), [p1, p2, p3, p4])
        # AI confidence: nulls last in both directions; img1 uses best=0.85 (not 0.30)
        self.assertEqual(self.listed_order({"sort": "ai_conf_asc"}), [p2, p1, p4, p3])
        self.assertEqual(self.listed_order({"sort": "ai_conf_desc"}), [p4, p1, p2, p3])
        # Species A-Z / Z-A
        self.assertEqual(self.listed_order({"sort": "species_asc"}), [p2, p3, p1, p4])
        self.assertEqual(self.listed_order({"sort": "species_desc"}), [p4, p1, p3, p2])
        # Most ROIs first (3, 2, then 1 newest-first: p4 before p2)
        self.assertEqual(self.listed_order({"sort": "most_boxes"}), [p1, p3, p4, p2])
        # Least ROIs first (1 newest-first: p4 before p2, then 2, then 3)
        self.assertEqual(self.listed_order({"sort": "least_boxes"}), [p4, p2, p3, p1])
        # File name A-Z
        self.assertEqual(self.listed_order({"sort": "filename_asc"}), [p2, p3, p1, p4])
        # Invalid sort param falls back cleanly to the default, which without a worked-out order is newest
        self.assertEqual(self.listed_order({"sort": "bogus"}), [p4, p3, p2, p1])


class BulkValidateImageDetailTests(PageBehaviourCase):
    """JSON detail endpoint for the inline Multi-validate ROI details popup modal."""

    def setUp(self):
        super().setUp()
        self.checker = get_user_model().objects.create_user("detail_checker", password="pw")
        self.uploader = get_user_model().objects.create_user("ai_uploader", password="pw")
        AreaGrant.objects.create(user=self.checker, area=areas.BULK_VALIDATE)
        self.taxon = make_taxon(
            valid_species_id="D-1",
            subfamily="Scolytinae",
            tribe="Xyleborini",
            genus="Xyleborus",
            species="affinis",
            authority="Eichhoff, 1868",
            scientific_name="Xyleborus affinis",
        )
        self.alt_taxon = make_taxon(
            valid_species_id="D-2",
            scientific_name="Xyleborus ferrugineus",
        )
        self.image = make_image(
            full_path_at_import="classifier/deadbeef/specimen.jpg",
            image_institution="UF Forest Entomology",
            photographer="Dr. Beetle",
            image_date_taken=date(2025, 4, 12),
            image_notes="Mounted dorsal view",
            image_width=1600,
            image_height=1200,
            added_by=self.uploader,
        )
        self.roi1 = make_beetle(
            image=self.image,
            taxon=self.taxon,
            bbox_x=0.1,
            bbox_y=0.1,
            bbox_width=0.4,
            bbox_height=0.4,
            bbox_is_validated=False,
            depicts_specimen="UF-9001",
            depicts_name_verbatim="Xyleborus affinis Eich.",
            alias_id="CAT-77",
            aspect="dorsal",
            collection_country="USA",
            collection_stateProvince="Florida",
            specimen_sex="Female",
            specimen_type_status="Paratype",
            specimen_notes="Clean specimen",
            label_source=Beetles.LabelSource.TAXONOMIST,
            label_source_detail="Dr. Taxon",
        )
        self.roi2 = make_beetle(
            image=self.image,
            taxon=None,
            bbox_x=0.2,
            bbox_y=0.2,
            bbox_width=0.4,
            bbox_height=0.4,
            bbox_is_validated=False,
        )
        # Soft-deleted ROI must never appear in the details payload
        make_beetle(image=self.image, taxon=self.alt_taxon, bbox="unvalidated", is_deleted=True)

        ModelPrediction.objects.create(
            roi=self.roi1,
            valid_species_id="D-2",
            taxon=self.alt_taxon,
            confidence=0.41,
            model_name="ibbi-small",
            model_version="1.0",
        )
        ModelPrediction.objects.create(
            roi=self.roi1,
            valid_species_id="D-1",
            taxon=self.taxon,
            confidence=0.93,
            model_name="ibbi-large",
            model_version="2.0",
        )

    def test_permissions_and_methods(self):
        url = reverse("bulk_validate_image_detail", args=[self.image.pk])
        self.assertRedirectsToLogin(self.client.get(url))

        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(url).status_code, 403)

        self.client.force_login(self.checker)
        self.assertEqual(self.client.post(url).status_code, 405)
        self.assertEqual(self.client.get(reverse("bulk_validate_image_detail", args=[uuid.uuid4()])).status_code, 404)

    def test_returns_full_image_and_roi_payload(self):
        ImageLock.objects.create(image_asset=self.image, locked_by=self.uploader)
        self.client.force_login(self.checker)

        res = self.client.get(reverse("bulk_validate_image_detail", args=[self.image.pk]))
        self.assertEqual(res.status_code, 200)
        data = res.json()

        self.assertEqual(data["id"], str(self.image.pk))
        self.assertEqual(data["image_institution"], "UF Forest Entomology")
        self.assertEqual(data["photographer"], "Dr. Beetle")
        self.assertEqual(data["image_date_taken"], "2025-04-12")
        self.assertEqual(data["image_notes"], "Mounted dorsal view")
        self.assertEqual(data["full_path_at_import"], "classifier/deadbeef/specimen.jpg")
        self.assertEqual(data["image_width"], 1600)
        self.assertEqual(data["image_height"], 1200)
        self.assertFalse(data["is_validated"])
        self.assertEqual(data["added_by"], "ai_uploader")
        self.assertEqual(data["lock_label"], "Open in Annotate (ai_uploader)")
        self.assertEqual(data["annotate_url"], f"{reverse('tool_annotate')}?image={self.image.pk}")
        self.assertFalse(data["can_annotate"])
        self.assertGreater(data["max_box_overlap_pct"], 0)

        self.assertEqual(len(data["rois"]), 2)
        r1 = data["rois"][0]
        self.assertEqual(r1["id"], str(self.roi1.pk))
        self.assertEqual(r1["detail_url"], reverse("beetle_detail", args=[self.roi1.pk]))
        self.assertEqual(r1["scientific_name"], "Xyleborus affinis")
        self.assertEqual(r1["subfamily"], "Scolytinae")
        self.assertEqual(r1["tribe"], "Xyleborini")
        self.assertEqual(r1["genus"], "Xyleborus")
        self.assertEqual(r1["species"], "affinis")
        self.assertEqual(r1["authority"], "Eichhoff, 1868")
        self.assertEqual(r1["depicts_specimen"], "UF-9001")
        self.assertEqual(r1["depicts_name_verbatim"], "Xyleborus affinis Eich.")
        self.assertEqual(r1["alias_id"], "CAT-77")
        self.assertEqual(r1["aspect"], "dorsal")
        self.assertEqual(r1["collection_country"], "USA")
        self.assertEqual(r1["collection_stateProvince"], "Florida")
        self.assertEqual(r1["specimen_sex"], "Female")
        self.assertEqual(r1["specimen_type_status"], "Paratype")
        self.assertEqual(r1["specimen_notes"], "Clean specimen")
        self.assertEqual(r1["label_source_label"], "Taxonomist ID")
        self.assertEqual(r1["label_source_detail"], "Dr. Taxon")
        self.assertEqual(r1["bbox_x"], 0.1)
        self.assertFalse(r1["bbox_is_validated"])

        # Predictions sorted highest confidence first
        self.assertEqual(len(r1["ai_predictions"]), 2)
        self.assertEqual(r1["ai_predictions"][0]["model_name"], "ibbi-large")
        self.assertEqual(r1["ai_predictions"][0]["species"], "Xyleborus affinis")
        self.assertEqual(r1["ai_predictions"][0]["confidence_pct"], 93)
        self.assertEqual(r1["ai_predictions"][1]["model_name"], "ibbi-small")
        self.assertEqual(r1["ai_predictions"][1]["confidence_pct"], 41)

        r2 = data["rois"][1]
        self.assertEqual(r2["label_source_label"], "Not recorded")
        self.assertEqual(r2["ai_predictions"], [])

        # Soft-deleted image returns 404
        ImageAsset.objects.filter(pk=self.image.pk).update(is_deleted=True)
        self.assertEqual(self.client.get(reverse("bulk_validate_image_detail", args=[self.image.pk])).status_code, 404)

    def test_card_overlap_and_metadata_use_constant_queries(self):
        self.client.force_login(self.checker)
        # Measure query count with 1 eligible image vs 6 eligible images (each with 2 overlapping boxed ROIs + predictions)
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        base_img = make_image(image_institution="Inst Base", photographer="Photo Base")
        b_a = make_beetle(image=base_img, taxon=self.taxon, aspect="dorsal", bbox_x=0.1, bbox_y=0.1, bbox_width=0.4, bbox_height=0.4, bbox_is_validated=False)
        b_b = make_beetle(image=base_img, taxon=self.alt_taxon, aspect="lateral", bbox_x=0.15, bbox_y=0.15, bbox_width=0.4, bbox_height=0.4, bbox_is_validated=False)
        ModelPrediction.objects.create(roi=b_a, valid_species_id="D-1", confidence=0.80, model_name="m1")
        ModelPrediction.objects.create(roi=b_b, valid_species_id="D-2", confidence=0.60, model_name="m1")

        # Warm caches (site notice / access defaults) before comparing 1 card vs 6 cards
        self.assertEqual(
            self.client.get(reverse("bulk_validate"), {"partial": "1"}, HTTP_X_REQUESTED_WITH="XMLHttpRequest").status_code,
            200,
        )

        bulk_validate.bump_bulk_validate_cache()
        with CaptureQueriesContext(connection) as q_one:
            res1 = self.client.get(reverse("bulk_validate"), {"partial": "1"}, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
            self.assertEqual(res1.status_code, 200)

        for idx in range(5):
            extra_img = make_image(image_institution=f"Inst {idx}", photographer=f"Photo {idx}")
            r_a = make_beetle(image=extra_img, taxon=self.taxon, aspect="dorsal", bbox_x=0.1, bbox_y=0.1, bbox_width=0.4, bbox_height=0.4, bbox_is_validated=False)
            r_b = make_beetle(image=extra_img, taxon=self.alt_taxon, aspect="lateral", bbox_x=0.15, bbox_y=0.15, bbox_width=0.4, bbox_height=0.4, bbox_is_validated=False)
            ModelPrediction.objects.create(roi=r_a, valid_species_id="D-1", confidence=0.80, model_name="m1")
            ModelPrediction.objects.create(roi=r_b, valid_species_id="D-2", confidence=0.60, model_name="m1")

        bulk_validate.bump_bulk_validate_cache()
        with CaptureQueriesContext(connection) as q_six:
            res6 = self.client.get(reverse("bulk_validate"), {"partial": "1"}, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
            self.assertEqual(res6.status_code, 200)

        self.assertEqual(len(q_six), len(q_one))

    def test_select_checkbox_pinned_to_top_left_of_card_thumbnail(self):
        ready_img = make_image(image_institution="UF", photographer="Dr. Ready")
        make_beetle(image=ready_img, taxon=self.taxon, aspect="dorsal", bbox="unvalidated")
        self.client.force_login(self.checker)
        html = self.client.get(reverse("bulk_validate"), {"ssr": "1"}).content.decode()
        stage_css = html[html.index(".bv-thumb-stage {"):]
        stage_css = stage_css[:stage_css.index("}")]
        self.assertIn("position: relative;", stage_css)
        pick_css = html[html.index(".bv-pick-badge {"):]
        pick_css = pick_css[:pick_css.index("}")]
        self.assertIn("position: absolute;", pick_css)
        self.assertIn("top: 0.5rem;", pick_css)
        self.assertIn("right: 0.5rem;", pick_css)
        card_start = html.index('data-testid="bulk-image"')
        thumb_start = html.index('bv-thumb-stage', card_start)
        pick_start = html.index('class="bv-pick-badge"', thumb_start)
        caption_start = html.index('data-testid="bulk-caption"', thumb_start)
        self.assertLess(thumb_start, pick_start)
        self.assertLess(pick_start, caption_start)

    def test_filter_drawer_stacks_above_card_checkboxes_and_sticky_bar(self):
        self.client.force_login(self.checker)
        html = self.client.get(reverse("bulk_validate"), {"ssr": "1"}).content.decode()
        panel_line = html[html.index('id="bulk-filters-panel"'):]
        panel_line = panel_line[:panel_line.index(">")]
        self.assertIn("z-30", panel_line)
        self.assertNotIn("z-10", panel_line)

        sticky_line = html[html.index('data-testid="bulk-sticky-bar"') - 160:html.index('data-testid="bulk-sticky-bar"')]
        self.assertIn("z-20", sticky_line)

        pick_css = html[html.index(".bv-pick-badge {"):]
        pick_css = pick_css[:pick_css.index("}")]
        self.assertIn("z-index: 10;", pick_css)

        lock_css = html[html.index(".bv-lock-badge {"):]
        lock_css = lock_css[:lock_css.index("}")]
        self.assertIn("z-index: 10;", lock_css)

        # Keep Image Browser's filter drawer aligned at z-30 too
        browser_html = self.client.get(reverse("beetles_image_browser")).content.decode()
        adv_line = browser_html[browser_html.index('id="advanced-filters"'):]
        adv_line = adv_line[:adv_line.index(">")]
        self.assertIn("z-30", adv_line)
