"""
Tests for Multi-validate cleanup, direct Specimen Detail link, Image Browser UI parity,
strict species + aspect baseline, Upload source include/exclude, expanded ROI filters +
Least ROIs first sort, Type specimens multi-select, and canonical Aspect dropdown/terminology.
"""
from datetime import timedelta
from html.parser import HTMLParser
from pathlib import Path
import re
import shutil
import subprocess
from urllib.parse import parse_qs, urlparse

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone

from beetlesgallery.beetles_app import areas, bulk_validate, orient_game
from beetlesgallery.beetles_app.classify_assist import AI_PAGE_INSTITUTION
from beetlesgallery.beetles_app.models import (
    AreaGrant,
    GameAnswer,
    GameRound,
    ImageAsset,
    ModelPrediction,
    OrientGameAnswer,
    PlayerSkill,
)
from beetlesgallery.beetles_app.test_auth_and_theme_rules import _find_prose_dash_lines
from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_beetle, make_image, make_taxon

User = get_user_model()
TEMPLATES = Path(settings.BASE_DIR) / "beetlesgallery" / "templates" / "beetles"


class _InlineScriptParser(HTMLParser):
    """Extract inline <script> blocks cleanly via HTMLParser (no regex on <script>)."""

    def __init__(self):
        super().__init__()
        self._in_script = False
        self._buf = []
        self.scripts = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() == "script" and not dict(attrs).get("src"):
            self._in_script = True
            self._buf = []

    def handle_endtag(self, tag):
        if tag.lower() == "script" and self._in_script:
            self.scripts.append("".join(self._buf))
            self._in_script = False
            self._buf = []

    def handle_data(self, data):
        if self._in_script:
            self._buf.append(data)


class _TagCollector(HTMLParser):
    """Collect start tags + inner text for targeted assertions without brittle regexes."""

    def __init__(self, predicate):
        super().__init__()
        self._predicate = predicate
        self._stack = []
        self.matches = []

    def handle_starttag(self, tag, attrs):
        attr_map = dict(attrs)
        if self._predicate(tag.lower(), attr_map):
            self._stack.append({"tag": tag.lower(), "attrs": attr_map, "text": [], "depth": 1})
        elif self._stack:
            self._stack[-1]["depth"] += 1

    def handle_data(self, data):
        if self._stack:
            self._stack[-1]["text"].append(data)

    def handle_endtag(self, tag):
        if not self._stack:
            return
        self._stack[-1]["depth"] -= 1
        if self._stack[-1]["depth"] == 0:
            item = self._stack.pop()
            item["visible_text"] = " ".join("".join(item["text"]).split())
            self.matches.append(item)


def _collect_tags(html, predicate):
    parser = _TagCollector(predicate)
    parser.feed(html)
    return parser.matches


class MultiValidateCleanupAndRoiFiltersTests(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        orient_game.clear_cache()
        bulk_validate.bump_bulk_validate_cache()
        self.checker = User.objects.create_user("mv_clean_checker", password="pw")
        AreaGrant.objects.create(user=self.checker, area=areas.BULK_VALIDATE)
        self.client.force_login(self.checker)
        self.taxon_a = make_taxon(
            valid_species_id="MC-1",
            subfamily="Scolytinae",
            tribe="Xyleborini",
            genus="Xyleborus",
            species="affinis",
            scientific_name="Xyleborus affinis",
        )
        self.taxon_b = make_taxon(
            valid_species_id="MC-2",
            subfamily="Scolytinae",
            tribe="Ipini",
            genus="Ips",
            species="typographus",
            scientific_name="Ips typographus",
        )
        self.voters = [User.objects.create_user(f"mc_voter_{i}", password="pw") for i in range(3)]

    def _settle_aspect(self, roi, choice):
        for u in self.voters:
            row = OrientGameAnswer.objects.create(player=u, beetle=roi, kind=OrientGameAnswer.Kind.OPEN, expected="")
            orient_game.answer(u, row.pk, choice)

    def _listed(self, params=None):
        query = dict(params or {})
        query["partial"] = "1"
        res = self.client.get(reverse("bulk_validate"), query, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertEqual(res.status_code, 200)
        return {str(i.pk) for i in res.context["page"].object_list}, res

    def _listed_order(self, params=None):
        query = dict(params or {})
        query["partial"] = "1"
        res = self.client.get(reverse("bulk_validate"), query, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertEqual(res.status_code, 200)
        return [str(i.pk) for i in res.context["page"].object_list]

    def test_details_button_links_directly_to_specimen_detail_in_new_tab_without_modal(self):
        img = make_image(image_institution="UF")
        # Second ROI has smaller bbox_y so it sorts first as primary_roi
        make_beetle(
            image=img, taxon=self.taxon_a, aspect="lateral",
            bbox_x=0.4, bbox_y=0.5, bbox_width=0.2, bbox_height=0.2, bbox_is_validated=False,
        )
        primary_roi = make_beetle(
            image=img, taxon=self.taxon_b, aspect="dorsal",
            bbox_x=0.1, bbox_y=0.1, bbox_width=0.2, bbox_height=0.2, bbox_is_validated=False,
        )

        res = self.client.get(reverse("bulk_validate"), {"ssr": "1"})
        self.assertEqual(res.status_code, 200)
        html = res.content.decode("utf-8")

        card_img = res.context["page"].object_list[0]
        self.assertEqual(card_img.primary_roi.pk, primary_roi.pk)

        details_links = _collect_tags(html, lambda tag, a: a.get("data-testid") == "bulk-details-btn")
        self.assertEqual(len(details_links), 1)
        link = details_links[0]
        self.assertEqual(link["tag"], "a")
        self.assertEqual(link["attrs"].get("href"), reverse("beetle_detail", args=[primary_roi.pk]))
        self.assertEqual(link["attrs"].get("target"), "_blank")
        self.assertEqual(link["attrs"].get("rel"), "noopener")
        self.assertEqual(link["visible_text"], "Details")
        self.assertIn("hit-area", link["attrs"].get("class", ""))
        self.assertIn("event.stopPropagation()", link["attrs"].get("onclick", ""))

        # Zero modal markup, modal CSS, or modal JS left in template
        tpl = (TEMPLATES / "bulk_validate.html").read_text(encoding="utf-8")
        for removed in (
            "bulk-roi-detail-modal",
            "bv-modal-backdrop",
            "bv-modal-dialog",
            "bv-details-btn",
            "openDetailModal",
            "renderModalData",
            "fetchDetailJson",
            "normalizeDetailUrl",
            "detailCache",
        ):
            self.assertNotIn(removed, tpl)

        # Backend endpoints stay intact for backwards compatibility and access golden contract
        detail_res = self.client.get(reverse("bulk_validate_image_detail", args=[img.pk]))
        self.assertEqual(detail_res.status_code, 200)

    def test_search_bar_search_button_and_dropdowns_match_image_browser(self):
        html = self.client.get(reverse("bulk_validate")).content.decode("utf-8")

        # Search input classes + helper line beneath it
        search_inputs = _collect_tags(html, lambda tag, a: tag == "input" and a.get("name") == "q")
        self.assertEqual(len(search_inputs), 1)
        input_classes = set(search_inputs[0]["attrs"].get("class", "").split())
        for cls in ("w-full", "rounded-lg", "border", "border-gray-200", "bg-white", "px-6", "py-4", "text-base", "text-gray-900", "shadow-md", "transition"):
            self.assertIn(cls, input_classes)
        self.assertIn(
            "Searches species name, specimen ID, institution, photographer, country, type status, or file name.",
            html,
        )

        # Search button uses btn-main px-12 (matching Image Browser), NOT btn-primary px-6
        submit_btns = _collect_tags(html, lambda tag, a: tag == "button" and a.get("type") == "submit")
        search_btn = next(b for b in submit_btns if b["visible_text"] == "Search")
        btn_classes = set(search_btn["attrs"].get("class", "").split())
        self.assertIn("btn-main", btn_classes)
        self.assertIn("px-12", btn_classes)
        self.assertNotIn("btn-primary", btn_classes)

        # Controls row: Search on the left, Sort by + Filters toggle on the right
        search_pos = html.index(">Search</button>")
        sort_pos = html.index('id="bv-sort"')
        filters_pos = html.index('id="toggle-filters-btn"')
        self.assertLess(search_pos, sort_pos)
        self.assertLess(sort_pos, filters_pos)

        # Dropdown batch buttons use "Select visible" (matching Image Browser), never "Select All"
        self.assertIn(">Select visible</button>", html)
        self.assertNotIn(">Select All</button>", html)

    def test_low_ai_confidence_and_named_checkboxes_removed_and_baseline_note_rendered(self):
        # Without BOXES permission -> Annotate is plain text
        html_no_boxes = self.client.get(reverse("bulk_validate")).content.decode("utf-8")
        for gone in (
            'name="low_ai_confidence"',
            'name="ai_max_conf"',
            'id="bv-low-ai-cb"',
            'id="bv-ai-max-conf"',
            "Low AI confidence",
            'name="named"',
            "Has species name",
            "Species naming",
            'name="types"',
            "Type specimens only",
            'name="from_ai"',
            'name="overlapping_rois"',
        ):
            self.assertNotIn(gone, html_no_boxes)

        notes = _collect_tags(html_no_boxes, lambda tag, a: a.get("data-testid") == "bulk-eligibility-note")
        self.assertEqual(len(notes), 1)
        self.assertEqual(
            notes[0]["visible_text"],
            "Shows unvalidated images where every boxed ROI already has a species name and an aspect. Use Annotate for the rest.",
        )
        note_pos = html_no_boxes.index('data-testid="bulk-eligibility-note"')
        note_block = html_no_boxes[note_pos:html_no_boxes.index("</p>", note_pos)]
        self.assertNotIn(reverse("tool_annotate"), note_block)

        # Info dialog states strict baseline and uses Aspect terminology without mentioning low AI confidence
        dialogs = _collect_tags(html_no_boxes, lambda tag, a: a.get("data-testid") == "bulk-info-dialog")
        self.assertEqual(len(dialogs), 1)
        dlg_text = dialogs[0]["visible_text"]
        self.assertIn("What appears here", dlg_text)
        self.assertIn("every boxed ROI already has both a species name and an aspect", dlg_text)
        self.assertIn("Specimen Detail page in a new tab", dlg_text)
        self.assertNotIn("low AI confidence", dlg_text.lower())
        self.assertNotIn("orientation", dlg_text.lower())

        # With BOXES permission -> Annotate is linked cleanly
        AreaGrant.objects.create(user=self.checker, area=areas.BOXES)
        html_with_boxes = self.client.get(reverse("bulk_validate")).content.decode("utf-8")
        note_pos2 = html_with_boxes.index('data-testid="bulk-eligibility-note"')
        note_block2 = html_with_boxes[note_pos2:html_with_boxes.index("</p>", note_pos2)]
        self.assertIn(f'href="{reverse("tool_annotate")}"', note_block2)

    def test_strict_species_and_aspect_baseline_excludes_unnamed_and_blank_sci_name_even_on_post(self):
        # 1. Eligible: real species + saved aspect
        img_ok = make_image()
        make_beetle(image=img_ok, bbox="unvalidated", taxon=self.taxon_a, aspect="dorsal")

        # 2. Eligible: real species + settled Aspect game proposal
        img_settled = make_image()
        roi_settled = make_beetle(image=img_settled, bbox="unvalidated", taxon=self.taxon_a, aspect="")
        self._settle_aspect(roi_settled, "lateral")

        # 3. Excluded: unnamed ROI with ModelPrediction + saved aspect
        img_ai = make_image()
        roi_ai = make_beetle(image=img_ai, bbox="unvalidated", taxon=None, aspect="dorsal")
        ModelPrediction.objects.create(
            roi=roi_ai, valid_species_id="MC-1", taxon=self.taxon_a, confidence=0.95, model_name="ibbi",
        )

        # 4. Excluded: unnamed ROI with trusted game species proposal + saved aspect
        img_game = make_image()
        roi_game = make_beetle(image=img_game, bbox="unvalidated", taxon=None, aspect="dorsal")
        expert = User.objects.create_user("mc_sp_expert", password="pw")
        for rank, branch in (
            ("subfamily", ""),
            ("tribe", "Scolytinae"),
            ("genus", "Xyleborini"),
            ("species", "Xyleborus"),
        ):
            PlayerSkill.objects.create(
                player=expert, rank=rank, branch=branch, correct=20, judged=20, lower_bound=0.9, proven=True,
            )
        rnd = GameRound.objects.create(
            player=expert, mode="classify", items=[{"a": str(roi_game.id), "b": None, "check": False, "flip": False}],
        )
        GameAnswer.objects.create(
            round=rnd, player=expert, index=0, mode="classify", roi=roi_game, is_check=False, skipped=False,
            subfamily="Scolytinae", tribe="Xyleborini", genus="Xyleborus", species="affinis",
        )

        # 5. Excluded: Taxon with blank scientific_name + saved aspect
        blank_taxon = make_taxon(valid_species_id="MC-BLANK", scientific_name="")
        img_blank_sci = make_image()
        make_beetle(image=img_blank_sci, bbox="unvalidated", taxon=blank_taxon, aspect="dorsal")

        # 6. Excluded: 2 boxed ROIs, one named and one unnamed (with AI pred)
        img_mixed = make_image()
        make_beetle(image=img_mixed, bbox="unvalidated", taxon=self.taxon_a, aspect="dorsal")
        roi_mixed_unnamed = make_beetle(image=img_mixed, bbox="unvalidated", taxon=None, aspect="lateral")
        ModelPrediction.objects.create(
            roi=roi_mixed_unnamed, valid_species_id="MC-2", taxon=self.taxon_b, confidence=0.90, model_name="ibbi",
        )

        listed_ids, _ = self._listed()
        self.assertEqual(listed_ids, {str(img_ok.pk), str(img_settled.pk)})

        # POST validation also enforces the baseline and refuses excluded images
        self.client.post(
            reverse("bulk_validate"),
            {"image": [str(img_ai.pk), str(img_game.pk), str(img_blank_sci.pk), str(img_mixed.pk)]},
        )
        for bad_img in (img_ai, img_game, img_blank_sci, img_mixed):
            self.assertFalse(ImageAsset.objects.get(pk=bad_img.pk).is_validated)

    def test_type_specimens_searchable_multiselect_dropdown_replaces_checkbox(self):
        img_holo = make_image()
        make_beetle(image=img_holo, bbox="unvalidated", taxon=self.taxon_a, aspect="dorsal", specimen_type_status="Holotype")
        img_para = make_image()
        make_beetle(image=img_para, bbox="unvalidated", taxon=self.taxon_a, aspect="dorsal", specimen_type_status="Paratype")
        img_none = make_image()
        make_beetle(image=img_none, bbox="unvalidated", taxon=self.taxon_b, aspect="lateral", specimen_type_status="")

        filters_res = self.client.get(reverse("bulk_validate_filters"))
        self.assertEqual(filters_res.status_code, 200)
        collection_filters = next(
            g["filters"] for g in filters_res.json()["filter_groups"] if g["category"] == "Collection"
        )
        type_cfg = next(f for f in collection_filters if f["param"] == "type_status")
        self.assertEqual(type_cfg["label"], "Type specimens")
        self.assertEqual(type_cfg["options"], ["None", "Holotype", "Paratype"])

        ids_holo_para, _ = self._listed({"type_status": ["Holotype", "Paratype"]})
        self.assertEqual(ids_holo_para, {str(img_holo.pk), str(img_para.pk)})
        ids_none, _ = self._listed({"type_status": "None"})
        self.assertEqual(ids_none, {str(img_none.pk)})

        # Active pill displays "Type specimens: Holotype"
        pill_html = self.client.get(reverse("bulk_validate"), {"type_status": "Holotype"}).content.decode("utf-8")
        self.assertIn("Type specimens: Holotype", pill_html)

        # Legacy ?types=1 and Python unvalidated_images(types_only=True) stay backwards-compatible
        ids_legacy, _ = self._listed({"types": "1"})
        self.assertEqual(ids_legacy, {str(img_holo.pk), str(img_para.pk)})
        self.assertEqual(
            {str(i.pk) for i in bulk_validate.unvalidated_images(types_only=True)},
            {str(img_holo.pk), str(img_para.pk)},
        )

    def test_upload_source_include_exclude_legacy_compat_pills_and_cache_key(self):
        img_ai_path = make_image(full_path_at_import="classifier/abc/beetle.jpg", image_institution="UF")
        make_beetle(image=img_ai_path, bbox="unvalidated", taxon=self.taxon_a, aspect="dorsal")

        img_ai_inst = make_image(full_path_at_import="imports/legacy.jpg", image_institution=AI_PAGE_INSTITUTION)
        make_beetle(image=img_ai_inst, bbox="unvalidated", taxon=self.taxon_a, aspect="dorsal")

        img_regular = make_image(full_path_at_import="uploads/regular.jpg", image_institution="UF")
        make_beetle(image=img_regular, bbox="unvalidated", taxon=self.taxon_b, aspect="dorsal")

        img_null_inst = make_image(full_path_at_import="uploads/null_inst.jpg", image_institution=None)
        make_beetle(image=img_null_inst, bbox="unvalidated", taxon=self.taxon_b, aspect="lateral")

        ai_set = {str(img_ai_path.pk), str(img_ai_inst.pk)}
        non_ai_set = {str(img_regular.pk), str(img_null_inst.pk)}

        self.assertEqual(self._listed({"upload_source": "only"})[0], ai_set)
        self.assertEqual(self._listed({"upload_source": "exclude"})[0], non_ai_set)
        self.assertEqual(self._listed({})[0], ai_set | non_ai_set)

        # Backwards compatibility: ?from_ai=1 -> only, ?from_ai=0 -> exclude, and Python kwarg from_ai=True
        self.assertEqual(self._listed({"from_ai": "1"})[0], ai_set)
        self.assertEqual(self._listed({"from_ai": "0"})[0], non_ai_set)
        self.assertEqual({str(i.pk) for i in bulk_validate.unvalidated_images(from_ai=True)}, ai_set)

        # Active pills and clean removal links
        for val, label in (("only", "Only AI identification"), ("exclude", "Exclude AI identification")):
            res = self.client.get(reverse("bulk_validate"), {"upload_source": val, "q": "a"})
            html = res.content.decode("utf-8")
            self.assertEqual(res.context["active_filter_count"], 1)
            self.assertIn(f"Upload source: {label}", html)
            pill_links = _collect_tags(
                html, lambda tag, a: tag == "a" and a.get("title") == "Click to remove filter"
            )
            upload_pill = next(p for p in pill_links if f"Upload source: {label}" in p["visible_text"])
            qs = parse_qs(urlparse(upload_pill["attrs"]["href"]).query)
            self.assertNotIn("upload_source", qs)
            self.assertEqual(qs.get("q"), ["a"])

        # Legacy ?from_ai=1 pill link strips from_ai cleanly too
        legacy_html = self.client.get(reverse("bulk_validate"), {"from_ai": "1", "q": "a"}).content.decode("utf-8")
        legacy_pills = _collect_tags(
            legacy_html, lambda tag, a: tag == "a" and a.get("title") == "Click to remove filter"
        )
        legacy_upload_pill = next(p for p in legacy_pills if "Upload source: Only AI identification" in p["visible_text"])
        legacy_qs = parse_qs(urlparse(legacy_upload_pill["attrs"]["href"]).query)
        self.assertNotIn("from_ai", legacy_qs)
        self.assertNotIn("upload_source", legacy_qs)
        self.assertEqual(legacy_qs.get("q"), ["a"])

        # Cached counts are separated by upload_source
        _, res_only = self._listed({"upload_source": "only"})
        _, res_excl = self._listed({"upload_source": "exclude"})
        _, res_all = self._listed({})
        self.assertEqual(res_only.context["total"], 2)
        self.assertEqual(res_excl.context["total"], 2)
        self.assertEqual(res_all.context["total"], 4)

    def test_roi_filter_single_multiple_overlapping_and_least_boxes_sort(self):
        base_time = timezone.now() - timedelta(days=3)

        # Single active boxed ROI (+ 1 soft-deleted boxed ROI + 1 unboxed ROI -> still counts as Single ROI!)
        img_single_old = make_image(full_path_at_import="uploads/s1.jpg")
        ImageAsset.objects.filter(pk=img_single_old.pk).update(created_at=base_time + timedelta(hours=1))
        make_beetle(image=img_single_old, bbox="unvalidated", taxon=self.taxon_a, aspect="dorsal")
        make_beetle(image=img_single_old, bbox="unvalidated", taxon=self.taxon_a, aspect="dorsal", is_deleted=True)
        make_beetle(image=img_single_old, bbox=None, taxon=self.taxon_a, aspect="dorsal")

        # Another single ROI, newer
        img_single_new = make_image(full_path_at_import="uploads/s2.jpg")
        ImageAsset.objects.filter(pk=img_single_new.pk).update(created_at=base_time + timedelta(hours=2))
        make_beetle(image=img_single_new, bbox="unvalidated", taxon=self.taxon_b, aspect="lateral")

        # Multiple ROIs (2 disjoint boxes -> multiple, NOT overlapping)
        img_two_disjoint = make_image(full_path_at_import="uploads/m2.jpg")
        ImageAsset.objects.filter(pk=img_two_disjoint.pk).update(created_at=base_time + timedelta(hours=3))
        make_beetle(image=img_two_disjoint, taxon=self.taxon_a, aspect="dorsal", bbox_is_validated=False, bbox_x=0.0, bbox_y=0.0, bbox_width=0.2, bbox_height=0.2)
        make_beetle(image=img_two_disjoint, taxon=self.taxon_a, aspect="lateral", bbox_is_validated=False, bbox_x=0.6, bbox_y=0.6, bbox_width=0.2, bbox_height=0.2)

        # Multiple ROIs (3 boxes with heavy overlap IoU = 1.0 -> multiple AND overlapping)
        img_three_overlap = make_image(full_path_at_import="uploads/m3.jpg")
        ImageAsset.objects.filter(pk=img_three_overlap.pk).update(created_at=base_time + timedelta(hours=4))
        make_beetle(image=img_three_overlap, taxon=self.taxon_a, aspect="dorsal", bbox_is_validated=False, bbox_x=0.1, bbox_y=0.1, bbox_width=0.4, bbox_height=0.4)
        make_beetle(image=img_three_overlap, taxon=self.taxon_a, aspect="dorsal", bbox_is_validated=False, bbox_x=0.1, bbox_y=0.1, bbox_width=0.4, bbox_height=0.4)
        make_beetle(image=img_three_overlap, taxon=self.taxon_b, aspect="lateral", bbox_is_validated=False, bbox_x=0.7, bbox_y=0.7, bbox_width=0.2, bbox_height=0.2)

        s_old, s_new, m2, m3 = str(img_single_old.pk), str(img_single_new.pk), str(img_two_disjoint.pk), str(img_three_overlap.pk)

        self.assertEqual(self._listed({"roi_filter": "single"})[0], {s_old, s_new})
        self.assertEqual(self._listed({"roi_filter": "multiple"})[0], {m2, m3})
        self.assertEqual(self._listed({"roi_filter": "overlapping"})[0], {m3})
        # Backwards compatibility: ?overlapping_rois=1 and Python kwarg
        self.assertEqual(self._listed({"overlapping_rois": "1"})[0], {m3})
        self.assertEqual({str(i.pk) for i in bulk_validate.unvalidated_images(overlapping_rois=True)}, {m3})

        # Sort choices order: Least ROIs first right after Most ROIs first
        sort_keys = [k for k, _ in bulk_validate.SORT_CHOICES]
        self.assertEqual(sort_keys.index("least_boxes"), sort_keys.index("most_boxes") + 1)
        self.assertEqual(dict(bulk_validate.SORT_CHOICES)["least_boxes"], "Least ROIs first")

        # Least ROIs first: 1-box newest first (s_new, s_old), then 2-box (m2), then 3-box (m3)
        self.assertEqual(self._listed_order({"sort": "least_boxes"}), [s_new, s_old, m2, m3])
        self.assertEqual(self._listed_order({"sort": "most_boxes"}), [m3, m2, s_new, s_old])
        # Combining roi_filter with sort works cleanly on Postgres
        self.assertEqual(self._listed_order({"roi_filter": "multiple", "sort": "least_boxes"}), [m2, m3])
        self.assertEqual(self._listed_order({"roi_filter": "multiple", "sort": "most_boxes"}), [m3, m2])
        self.assertEqual(self._listed_order({"roi_filter": "single", "sort": "species_asc"}), [s_new, s_old])

        # Active pills and cached counts differ per roi_filter
        for val, expected_label, expected_count in (
            ("single", "Single ROI", 2),
            ("multiple", "Multiple ROIs", 2),
            ("overlapping", "Heavily overlapping ROIs", 1),
        ):
            res = self.client.get(reverse("bulk_validate"), {"roi_filter": val, "ssr": "1"})
            self.assertEqual(res.context["total"], expected_count)
            self.assertEqual(res.context["active_filter_count"], 1)
            self.assertIn(f"ROIs: {expected_label}", res.content.decode("utf-8"))

        # Legacy ?overlapping_rois=1 active pill strips overlapping_rois cleanly
        legacy_html = self.client.get(reverse("bulk_validate"), {"overlapping_rois": "1"}).content.decode("utf-8")
        self.assertIn("ROIs: Heavily overlapping ROIs", legacy_html)
        pills = _collect_tags(legacy_html, lambda tag, a: tag == "a" and a.get("title") == "Click to remove filter")
        roi_pill = next(p for p in pills if "ROIs: Heavily overlapping ROIs" in p["visible_text"])
        qs = parse_qs(urlparse(roi_pill["attrs"]["href"]).query)
        self.assertNotIn("overlapping_rois", qs)
        self.assertNotIn("roi_filter", qs)

    def test_aspect_dropdown_canonical_labels_and_matching_direct_and_settled_proposals(self):
        img_dorsal_lower = make_image()
        make_beetle(image=img_dorsal_lower, bbox="unvalidated", taxon=self.taxon_a, aspect="dorsal")

        img_dorsal_upper = make_image()
        make_beetle(image=img_dorsal_upper, bbox="unvalidated", taxon=self.taxon_a, aspect="Dorsal")

        img_tilted_raw = make_image()
        make_beetle(image=img_tilted_raw, bbox="unvalidated", taxon=self.taxon_a, aspect="dorso-lateral")

        img_settled_prop = make_image()
        roi_prop = make_beetle(image=img_settled_prop, bbox="unvalidated", taxon=self.taxon_b, aspect="")
        self._settle_aspect(roi_prop, "dorsal+posterior")

        # Filter JSON exposes canonical labels (deduplicated) + settled proposal label + None
        filters_res = self.client.get(reverse("bulk_validate_filters"))
        self.assertEqual(filters_res.status_code, 200)
        details_filters = next(
            g["filters"] for g in filters_res.json()["filter_groups"] if g["category"] == "Image & ROI Details"
        )
        aspect_cfg = next(f for f in details_filters if f["param"] == "aspect")
        self.assertEqual(aspect_cfg["label"], "Aspect")
        self.assertEqual(
            aspect_cfg["options"],
            ["None", "Dorsal", "Tilted: Dorsal + Lateral", "Tilted: Dorsal + Posterior"],
        )

        # Filtering by canonical label matches case-insensitively and across synonyms
        self.assertEqual(
            self._listed({"aspect": "Dorsal"})[0],
            {str(img_dorsal_lower.pk), str(img_dorsal_upper.pk)},
        )
        self.assertEqual(
            self._listed({"aspect": "dorsal"})[0],
            {str(img_dorsal_lower.pk), str(img_dorsal_upper.pk)},
        )
        self.assertEqual(
            self._listed({"aspect": "Tilted: Dorsal + Lateral"})[0],
            {str(img_tilted_raw.pk)},
        )
        # Matches settled Aspect game proposal too!
        self.assertEqual(
            self._listed({"aspect": "Tilted: Dorsal + Posterior"})[0],
            {str(img_settled_prop.pk)},
        )
        # Filtering for an aspect with no matching ROIs returns empty set (never all images!)
        self.assertEqual(self._listed({"aspect": "Ventral"})[0], set())

        # Active pill displays canonical label even when raw query param is lowercase
        pill_html = self.client.get(reverse("bulk_validate"), {"aspect": "dorsal+posterior"}).content.decode("utf-8")
        self.assertIn("Aspect: Tilted: Dorsal + Posterior", pill_html)

        # Cards render <dt>Aspect</dt> and data-testid="bulk-aspect", never <dt>Orientation</dt>
        _, partial_res = self._listed({})
        partial_html = partial_res.content.decode("utf-8")
        self.assertIn("<dt>Aspect</dt>", partial_html)
        self.assertIn('data-testid="bulk-aspect"', partial_html)
        self.assertNotIn("<dt>Orientation</dt>", partial_html)

    def test_templates_hygiene_zero_dashes_and_inline_js_parses_in_node(self):
        for rel in (
            "bulk_validate.html",
            "includes/bulk_validate_results.html",
            "includes/_bulk_validate_active_pills.html",
        ):
            src = (TEMPLATES / rel).read_text(encoding="utf-8")
            self.assertEqual(_find_prose_dash_lines(src), [], f"Prose dash in {rel}")
            self.assertNotIn("innerHTML", src)
            # Zero margin classes on <i> icons
            icons = _collect_tags(src, lambda tag, _: tag == "i")
            for icon in icons:
                cls_tokens = icon["attrs"].get("class", "").split()
                margin_cls = [c for c in cls_tokens if re.match(r"^-?m[trblxy]?-", c)]
                self.assertEqual(margin_cls, [], f"Margin class on <i> in {rel}: {icon}")

        node = shutil.which("node")
        if node:
            src = (TEMPLATES / "bulk_validate.html").read_text(encoding="utf-8")
            parser = _InlineScriptParser()
            parser.feed(src)
            self.assertTrue(parser.scripts)
            for js in parser.scripts:
                cleaned = re.sub(r"\{\{[^}]+\}\}", "0", js)
                cleaned = re.sub(r"\{%[^%]+%\}", "", cleaned)
                res = subprocess.run([node, "--check", "-"], input=cleaned, capture_output=True, text=True)
                self.assertEqual(res.returncode, 0, res.stderr)
