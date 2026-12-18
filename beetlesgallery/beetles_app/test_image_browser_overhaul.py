"""Tests for PR 3: Image Browser filter parity, toolbars, dark-grey ticks, single spinner, detail tab deselection, and Annotate polish."""
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import SimpleTestCase, override_settings
from django.urls import reverse

from beetlesgallery.beetles_app import game_feedback, game_label_check
from beetlesgallery.beetles_app.models import Beetles, GameReport, LabelReview
from beetlesgallery.beetles_app.site_sections import TAB_CURRENT_KEY
from beetlesgallery.beetles_app.test_game import AFFINIS, SMALL_TRUST, TrustCase
from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_beetle, make_image, make_taxon
from beetlesgallery.beetles_app.utils import GAME_FILTER_CHOICES

TEMPLATES = Path(settings.BASE_DIR) / "beetlesgallery" / "templates" / "beetles"


class ImageBrowserAnnotationFilterTests(PageBehaviourCase):
    """Image Browser exposes every Annotation Status filter from Annotate and filters accurately."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.img_val_tax = make_image(image_institution="UF")
        cls.b_val_tax = make_beetle(
            image=cls.img_val_tax,
            bbox="validated",
            label_source=Beetles.LabelSource.TAXONOMIST,
        )
        cls.img_unval_exp = make_image(image_institution="BYU")
        cls.b_unval_exp = make_beetle(
            image=cls.img_unval_exp,
            bbox="unvalidated",
            label_source=Beetles.LabelSource.EXPERT,
        )
        cls.img_nobox_none = make_image(image_institution="FMNH")
        cls.b_nobox_none = make_beetle(
            image=cls.img_nobox_none,
            label_source="",
        )
        cls.img_ext = make_image(image_institution="USNM")
        cls.b_ext = make_beetle(
            image=cls.img_ext,
            bbox="unvalidated",
            label_source=Beetles.LabelSource.EXTERNAL,
        )

    def get(self, query=""):
        return self.client.get(f"/beetles/?{query}", HTTP_X_REQUESTED_WITH="XMLHttpRequest")

    def image_ids(self, response):
        return {b.image_asset_id for b in response.context["beetles"]}

    def test_annotation_status_dropdowns_match_annotate_parity(self):
        cache.clear()
        response = self.client.get(reverse("gallery_filters"))
        self.assertEqual(response.status_code, 200)
        groups = {g["category"]: g["filters"] for g in response.json()["filter_groups"]}
        self.assertIn("Annotation Status", groups)
        by_param = {f["param"]: f for f in groups["Annotation Status"]}

        self.assertEqual(by_param["has_rois"]["label"], "Has Bounding Boxes")
        self.assertEqual(by_param["has_rois"]["options"], ["Yes", "No"])

        self.assertEqual(by_param["image_validated"]["label"], "Image Validated")
        self.assertIn("Yes", by_param["image_validated"]["options"])
        self.assertIn("No", by_param["image_validated"]["options"])

        self.assertEqual(by_param["all_rois_val"]["label"], "Has all ROIs validated")
        self.assertEqual(by_param["all_rois_val"]["options"], ["Yes", "No"])

        self.assertEqual(by_param["label_source"]["label"], "Name Source")
        self.assertEqual(
            by_param["label_source"]["options"],
            ["None"] + [label for _, label in Beetles.LabelSource.choices],
        )

        self.assertEqual(by_param["game_filter"]["label"], "Game Label Proposals")
        self.assertEqual(
            by_param["game_filter"]["options"],
            [label for _, label in GAME_FILTER_CHOICES],
        )

    def test_has_rois_and_all_rois_val_filters_work(self):
        self.assertEqual(
            self.image_ids(self.get("has_rois=Yes")),
            {self.img_val_tax.id, self.img_unval_exp.id, self.img_ext.id},
        )
        self.assertEqual(
            self.image_ids(self.get("has_rois=No")),
            {self.img_nobox_none.id},
        )
        self.assertEqual(
            self.image_ids(self.get("all_rois_val=Yes")),
            {self.img_val_tax.id},
        )
        self.assertEqual(
            self.image_ids(self.get("all_rois_val=No")),
            {self.img_unval_exp.id, self.img_ext.id},
        )

    def test_label_source_filter_supports_human_labels_and_none(self):
        self.assertEqual(
            self.image_ids(self.get("label_source=Taxonomist+ID")),
            {self.img_val_tax.id},
        )
        self.assertEqual(
            self.image_ids(self.get("label_source=Expert+ID")),
            {self.img_unval_exp.id},
        )
        self.assertEqual(
            self.image_ids(self.get("label_source=External+ID")),
            {self.img_ext.id},
        )
        self.assertEqual(
            self.image_ids(self.get("label_source=None")),
            {self.img_nobox_none.id},
        )
        self.assertEqual(
            self.image_ids(self.get("label_source=Taxonomist+ID&label_source=None")),
            {self.img_val_tax.id, self.img_nobox_none.id},
        )

    def test_annotate_page_includes_label_source_without_duplicating_game_filter(self):
        cache.clear()
        self.client.force_login(self.staff)
        response = self.client.get(reverse("tool_annotate"))
        self.assertEqual(response.status_code, 200)
        groups = dict(response.context["filter_groups"])
        params = [f["param"] for f in groups["Annotation Status"]]
        self.assertIn("label_source", params)
        self.assertNotIn("game_filter", params)


@override_settings(GAME_PROPOSALS_NEED_LEVEL=False, **SMALL_TRUST)
class ImageBrowserGameFilterTests(TrustCase):
    """Game Label Proposals filter in Image Browser reuses the exact Annotate proposal logic."""

    def setUp(self):
        super().setUp()
        self.players = [get_user_model().objects.create_user(f"ibp{i}", password="pw") for i in range(3)]
        self.prove(self.user, self.t_affinis)

        self.waiting = self.roi(validated=False)
        for p in self.players:
            self.answer(p, self.waiting, check=False, **AFFINIS)

        self.expert = self.roi(validated=False)
        self.label(self.user, self.expert, self.t_ferr)

        self.reported = self.roi(self.t_ferr, validated=False)
        game_feedback.create_report(self.players[0], self.reported, GameReport.Reason.WRONG_LABEL)

        self.disputed = self.roi(self.t_affinis)
        game_label_check.flag([{
            "roi": self.disputed,
            "rank": "species",
            "label": "Xyleborus affinis",
            "alternative": "Xyleborus ferrugineus",
            "answers": 5,
            "wrong_share": 0.8,
            "agree_share": 1.0,
        }])

        self.applied = self.roi(self.t_affinis, validated=False)
        LabelReview.objects.create(
            roi=self.applied,
            decision=LabelReview.Decision.ACCEPTED,
            taxon=self.t_affinis,
            answers=3,
        )
        cache.clear()
        self.client.force_login(self.staff)

    def image_ids(self, *values):
        response = self.client.get(
            reverse("beetles_image_browser"),
            {"game_filter": list(values)},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(response.status_code, 200)
        return {b.image_asset_id for b in response.context["beetles"]}

    def test_each_game_filter_mode_matches_annotate_logic(self):
        self.assertEqual(
            self.image_ids("Proposals waiting"),
            {self.waiting.image_asset_id, self.expert.image_asset_id},
        )
        self.assertEqual(
            self.image_ids("Expert-backed proposals"),
            {self.expert.image_asset_id},
        )
        self.assertEqual(
            self.image_ids("Reported by players"),
            {self.reported.image_asset_id},
        )
        self.assertEqual(
            self.image_ids("Disputed validated labels"),
            {self.disputed.image_asset_id},
        )
        self.assertEqual(
            self.image_ids("Applied from the game"),
            {self.applied.image_asset_id},
        )

    def test_multiple_game_filter_values_are_ored(self):
        self.assertEqual(
            self.image_ids("Reported by players", "Applied from the game"),
            {self.reported.image_asset_id, self.applied.image_asset_id},
        )


class ImageBrowserToolbarAndThemeTests(PageBehaviourCase):
    """Toolbar layout, dark grey dropdown ticks, single loading spinner, icons, and titles."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        taxon = make_taxon(scientific_name="Ips typographus")
        for _ in range(2):
            make_beetle(image=make_image(image_institution="UF"), taxon=taxon, bbox="validated")

    def test_top_and_bottom_toolbar_order_and_inline_controls(self):
        self.client.force_login(self.user)
        html = self.client.get(
            "/beetles/?per_page=1&page=1", HTTP_X_REQUESTED_WITH="XMLHttpRequest"
        ).content.decode()

        # Top bar: Row 1 (count + download + deselect) above Row 2 (Cards|Gallery toggle inline with pager)
        top_actions_idx = html.index('data-testid="gallery-top-actions"')
        top_nav_idx = html.index('data-testid="gallery-top-nav"')
        card_view_idx = html.index('id="card-view"')
        bottom_nav_idx = html.index('data-testid="gallery-bottom-nav"')
        bottom_actions_idx = html.index('data-testid="gallery-bottom-actions"')

        self.assertLess(top_actions_idx, top_nav_idx)
        self.assertLess(top_nav_idx, card_view_idx)
        self.assertLess(card_view_idx, bottom_nav_idx)
        self.assertLess(bottom_nav_idx, bottom_actions_idx)

        top_actions = html[top_actions_idx:top_nav_idx]
        self.assertIn('data-testid="gallery-top-count"', top_actions)
        self.assertIn('data-testid="select-page-btn"', top_actions)
        self.assertIn("Select page", top_actions)
        self.assertIn('data-testid="download-selected"', top_actions)
        self.assertIn('data-testid="download-all"', top_actions)
        self.assertIn("Deselect all", top_actions)
        self.assertNotIn("pagination-nav", top_actions)

        top_nav = html[top_nav_idx:card_view_idx]
        self.assertIn('id="view-toggle-card"', top_nav)
        self.assertIn('id="view-toggle-gallery"', top_nav)
        self.assertIn("pagination-nav", top_nav)
        self.assertIn("fi-rr-list", top_nav)
        self.assertIn("fi-rr-apps", top_nav)

        bottom_nav = html[bottom_nav_idx:bottom_actions_idx]
        self.assertIn("pagination-nav", bottom_nav)
        self.assertIn('data-testid="gallery-bottom-count"', bottom_nav)
        self.assertLess(bottom_nav.index("pagination-nav"), bottom_nav.index('data-testid="gallery-bottom-count"'))

        bottom_actions = html[bottom_actions_idx:]
        self.assertIn('data-testid="select-page-btn-bottom"', bottom_actions)
        self.assertIn('data-testid="download-selected"', bottom_actions)
        self.assertIn('data-testid="download-all"', bottom_actions)
        self.assertIn("Deselect all", bottom_actions)

    def test_select_page_button_hidden_on_empty_results_and_visible_for_all_users(self):
        # Visible for anonymous, basic user, and superuser when matches exist; omitted when 0 matches
        for actor in (None, self.user, self.superuser):
            self.client.logout()
            if actor is not None:
                self.client.force_login(actor)
            non_empty = self.client.get(
                "/beetles/?per_page=10", HTTP_X_REQUESTED_WITH="XMLHttpRequest"
            ).content.decode()
            self.assertIn('data-testid="select-page-btn"', non_empty)
            self.assertIn('data-testid="select-page-btn-bottom"', non_empty)

            empty = self.client.get(
                "/beetles/?q=definitely-no-matching-beetle-xyz", HTTP_X_REQUESTED_WITH="XMLHttpRequest"
            ).content.decode()
            self.assertNotIn('data-testid="select-page-btn"', empty)
            self.assertNotIn('data-testid="select-page-btn-bottom"', empty)

    def test_select_page_runtime_toggles_download_and_assign_selection(self):
        import json
        import shutil
        import subprocess

        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")

        src = (TEMPLATES / "image_browser.html").read_text(encoding="utf-8")
        start = src.index("// --- 4. Selection Persistence (Existing Logic) ---")
        end = src.index("// --- 5. Copy a record id:")
        sel_js = src[start:end]

        probe = r"""
        const store = {};
        const sessionStorage = {
          getItem: (k) => (k in store ? store[k] : null),
          setItem: (k, v) => { store[k] = String(v); },
        };
        const digitGroupsText = (n) => String(n);
        const makeClassList = (initial = []) => {
          const s = new Set(initial);
          return {
            add: (...c) => c.forEach(x => s.add(x)),
            remove: (...c) => c.forEach(x => s.delete(x)),
            toggle: (c, force) => { if (force === undefined) { s.has(c) ? s.delete(c) : s.add(c); } else if (force) s.add(c); else s.delete(c); },
            contains: (c) => s.has(c),
          };
        };
        const makeCheckbox = (id, assetId) => ({
          value: id,
          checked: false,
          assetId,
          classList: makeClassList(['row-select']),
          hasAttribute: (a) => a === 'data-assign-checkbox' && Boolean(assetId),
          getAttribute: (a) => (a === 'data-image-asset-id' ? assetId : null),
        });
        let pageCheckboxes = [
          makeCheckbox('b1', 'a1'), makeCheckbox('b1', 'a1'),
          makeCheckbox('b2', 'a2'), makeCheckbox('b2', 'a2'),
          makeCheckbox('b3', 'a3'), makeCheckbox('b3', 'a3'),
        ];
        const selectLabel = { textContent: 'Select page' };
        const selectBtn = {
          classList: makeClassList(['select-page-btn']),
          attrs: { 'aria-pressed': 'false' },
          setAttribute(k, v) { this.attrs[k] = v; },
          querySelector(sel) { return sel === '.select-page-label' ? selectLabel : null; },
          closest(sel) { return sel.includes('.select-page-btn') ? this : null; },
        };
        const clearBtn = {
          classList: makeClassList(['clear-selection-btn', 'hidden']),
          closest(sel) { return sel.includes('.clear-selection-btn') ? this : null; },
        };
        const downloadBtn = { disabled: true };
        const countSpan = { textContent: '0' };
        const listeners = {};
        const document = {
          addEventListener(ev, fn) { (listeners[ev] = listeners[ev] || []).push(fn); },
          getElementById(id) { return id === 'global-selection-count' ? countSpan : null; },
          querySelectorAll(sel) {
            if (sel === '#gallery-results-container .row-select' || sel === '.row-select') return pageCheckboxes;
            if (sel === '.select-page-btn') return [selectBtn];
            if (sel === '.selected-count') return [countSpan];
            if (sel === '.download-selected-btn') return [downloadBtn];
            if (sel === '.clear-selection-btn, #clear-selection-btn') return [clearBtn];
            return [];
          },
        };
        const trackedAssets = {};
        const window = {
          _trackAssignCheckbox(cb) {
            if (cb.checked && cb.assetId) trackedAssets[cb.value] = cb.assetId;
            else delete trackedAssets[cb.value];
          },
          _clearAssignSelection() {
            Object.keys(trackedAssets).forEach(k => delete trackedAssets[k]);
          },
          _syncAssignSelectionUI() {},
        };
        """ + sel_js + r"""
        const click = (target) => (listeners.click || []).forEach(fn => fn({ target, preventDefault() {} }));
        const change = (target) => (listeners.change || []).forEach(fn => fn({ target }));

        // 1. Initial state
        const s0 = { label: selectLabel.textContent, pressed: selectBtn.attrs['aria-pressed'], count: countSpan.textContent, dlDisabled: downloadBtn.disabled };

        // 2. Click Select page -> selects all 3 unique beetles + tracks asset IDs
        click(selectBtn);
        const s1 = { label: selectLabel.textContent, pressed: selectBtn.attrs['aria-pressed'], count: countSpan.textContent, dlDisabled: downloadBtn.disabled, clearHidden: clearBtn.classList.contains('hidden'), assets: Object.assign({}, trackedAssets), allChecked: pageCheckboxes.every(c => c.checked) };

        // 3. Untick 1 beetle -> 2 left, button reverts to Select page
        pageCheckboxes[2].checked = false;
        change(pageCheckboxes[2]);
        const s2 = { label: selectLabel.textContent, pressed: selectBtn.attrs['aria-pressed'], count: countSpan.textContent, assets: Object.assign({}, trackedAssets) };

        // 4. Click Select page again -> re-selects the unticked one (back to 3)
        click(selectBtn);
        const s3 = { label: selectLabel.textContent, pressed: selectBtn.attrs['aria-pressed'], count: countSpan.textContent, assets: Object.assign({}, trackedAssets) };

        // 5. Simulate moving to page 2 while page 1 stays selected, select page 2, then deselect only page 2
        pageCheckboxes = [makeCheckbox('b4', 'a4'), makeCheckbox('b4', 'a4')];
        updateUI();
        const s4_before = { label: selectLabel.textContent, pressed: selectBtn.attrs['aria-pressed'], count: countSpan.textContent };
        click(selectBtn);
        const s4_after = { label: selectLabel.textContent, pressed: selectBtn.attrs['aria-pressed'], count: countSpan.textContent, assets: Object.assign({}, trackedAssets) };
        click(selectBtn);
        const s5_deselect_p2 = { label: selectLabel.textContent, pressed: selectBtn.attrs['aria-pressed'], count: countSpan.textContent, assets: Object.assign({}, trackedAssets) };

        process.stdout.write(JSON.stringify({ s0, s1, s2, s3, s4_before, s4_after, s5_deselect_p2 }));
        """
        run = subprocess.run([node, "-e", probe], check=True, capture_output=True, text=True)
        out = json.loads(run.stdout)
        self.assertEqual(out["s0"], {"label": "Select page", "pressed": "false", "count": "0", "dlDisabled": True})
        self.assertEqual(out["s1"]["label"], "Deselect page")
        self.assertEqual(out["s1"]["pressed"], "true")
        self.assertEqual(out["s1"]["count"], "3")
        self.assertFalse(out["s1"]["dlDisabled"])
        self.assertFalse(out["s1"]["clearHidden"])
        self.assertTrue(out["s1"]["allChecked"])
        self.assertEqual(out["s1"]["assets"], {"b1": "a1", "b2": "a2", "b3": "a3"})
        self.assertEqual(out["s2"]["label"], "Select page")
        self.assertEqual(out["s2"]["pressed"], "false")
        self.assertEqual(out["s2"]["count"], "2")
        self.assertEqual(out["s2"]["assets"], {"b1": "a1", "b3": "a3"})
        self.assertEqual(out["s3"]["label"], "Deselect page")
        self.assertEqual(out["s3"]["count"], "3")
        self.assertEqual(out["s4_before"], {"label": "Select page", "pressed": "false", "count": "3"})
        self.assertEqual(out["s4_after"]["label"], "Deselect page")
        self.assertEqual(out["s4_after"]["count"], "4")
        self.assertEqual(out["s4_after"]["assets"], {"b1": "a1", "b2": "a2", "b3": "a3", "b4": "a4"})
        self.assertEqual(out["s5_deselect_p2"]["label"], "Select page")
        self.assertEqual(out["s5_deselect_p2"]["count"], "3")
        self.assertEqual(out["s5_deselect_p2"]["assets"], {"b1": "a1", "b2": "a2", "b3": "a3"})

    def test_image_browser_title_single_loading_overlay_and_dark_grey_ticks(self):
        html = self.client.get("/beetles/").content.decode()
        self.assertIn("<title>Beetle image browser | Bark & Ambrosia Beetle Gallery</title>", html)

        # Single unified dimmed-page overlay from base.html (no duplicate #page-loading-overlay)
        self.assertNotIn('id="page-loading-overlay"', html)
        self.assertIn('id="nav-loading-indicator"', html)
        self.assertIn('class="nav-loading-box"', html)
        self.assertIn('class="loading-spinner nav-spinner"', html)
        self.assertIn('<span class="nav-loading-text">Loading</span>', html)
        self.assertNotIn("Loading image browser...", html)
        self.assertNotIn("Please wait while we fetch the data", html)
        # Ordinary link clicks should not trigger duplicate #page-loading-overlay
        self.assertNotIn('a[href*="beetles"]', html)

        # Dark grey dropdown ticks matching Bulk Validate & shared AJAX loading helpers
        tpl = (TEMPLATES / "image_browser.html").read_text(encoding="utf-8")
        self.assertIn("window.showPageLoading", tpl)
        self.assertIn("window.hidePageLoading", tpl)
        self.assertIn("bg-gray-600 border-gray-600 text-white", tpl)
        self.assertIn("'bg-gray-600', 'border-gray-600', 'text-white'", tpl)
        self.assertNotIn("bg-gray-800", tpl)
        self.assertNotIn("border-gray-800", tpl)

        # Canonical download and chevron icons
        self.client.force_login(self.user)
        authed = self.client.get("/beetles/").content.decode()
        self.assertIn("fi-rr-download", authed)
        self.assertIn("fi-rr-angle-small-down", authed)

    def test_mobile_card_field_grid_stacks_without_label_overlap(self):
        image = make_image(image_institution="University of Florida", photographer="Dr. Jane Entomologist")
        make_beetle(image=image, bbox="validated")
        html = self.client.get("/beetles/", HTTP_X_REQUESTED_WITH="XMLHttpRequest").content.decode()
        self.assertIn('<dl class="grid grid-cols-1 sm:grid-cols-3 gap-x-3 gap-y-1 sm:gap-y-1.5 text-sm items-baseline mt-3">', html)
        dt_cls = "text-xs sm:text-sm font-medium sm:font-normal text-gray-500 sm:text-gray-600 sm:col-span-1 min-w-0 break-words"
        dd_cls = "sm:col-span-2 text-gray-800 min-w-0 truncate mb-1 sm:mb-0"
        self.assertIn(f'<dt class="{dt_cls}">Institution</dt>', html)
        self.assertIn(f'<dt class="{dt_cls}">Photographer</dt>', html)
        self.assertIn(f'<dd class="{dd_cls}">Dr. Jane Entomologist</dd>', html)


class SpecimenDetailTabDeselectionAndTitleTests(PageBehaviourCase):
    """Specimen detail deselects Browse in the Images tab strip and sets a dynamic page title."""

    def test_detail_deselects_browse_tab_and_sets_dynamic_title(self):
        taxon = make_taxon(scientific_name="Xyleborus affinis")
        beetle = make_beetle(image=make_image(image_file="tests/photo.jpg"), taxon=taxon, bbox="validated")
        self.client.force_login(self.superuser)

        response = self.client.get(reverse("beetle_detail", args=[beetle.id]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context[TAB_CURRENT_KEY], "__none__")

        html = response.content.decode()
        self.assertIn("<title>Xyleborus affinis | Bark & Ambrosia Beetle Gallery</title>", html)

        tabs_start = html.index('data-testid="page-tabs"')
        tabs_html = html[tabs_start:html.index("</nav>", tabs_start)]
        self.assertIn('data-testid="tab-images-browse"', tabs_html)
        self.assertNotIn('aria-current="page"', tabs_html)
        self.assertNotIn("tab-segment-active", tabs_html)
        self.assertIn("fi-rr-edit", html)
        self.assertIn("fi-rr-copy", html)
        self.assertIn("fi-rr-check", html)

    def test_unidentified_specimen_uses_specimen_fallback_title(self):
        beetle = make_beetle(image=make_image(image_file="tests/photo.jpg"))
        self.client.force_login(self.user)
        html = self.client.get(reverse("beetle_detail", args=[beetle.id])).content.decode()
        self.assertIn("<title>Specimen | Bark & Ambrosia Beetle Gallery</title>", html)


class AnnotateDesktopPolishTests(SimpleTestCase):
    """Annotate page aligns section tabs, prevents desktop vertical clipping, and aligns theme tokens."""

    def setUp(self):
        self.source = (TEMPLATES / "tool_annotate.html").read_text(encoding="utf-8")

    def test_title_and_full_width_section_tabs_alignment(self):
        self.assertIn("{% block title %}Image annotation | Bark & Ambrosia Beetle Gallery{% endblock %}", self.source)
        self.assertIn(".section-tabs-bar {", self.source)
        tabs_rule = self.source[self.source.index(".section-tabs-bar {"):]
        tabs_rule = tabs_rule[:tabs_rule.index("}")]
        self.assertIn("max-width: 100% !important;", tabs_rule)
        self.assertIn("padding-left: 1rem !important;", tabs_rule)
        self.assertIn("padding-right: 1rem !important;", tabs_rule)

    def test_annot_row_subtracts_header_and_tabs_cleanly(self):
        self.assertIn("height: calc(100vh - 13.5rem);", self.source)
        self.assertNotIn("height: calc(100vh - 8rem);", self.source)

    def test_spinners_dropdown_ticks_and_palette_alignment(self):
        self.assertNotIn("fi-rr-spinner", self.source)
        self.assertIn(".loading-spinner {", self.source)
        self.assertIn("bg-gray-600 border-gray-600 text-white", self.source)
        self.assertNotIn("bg-gray-500 border-gray-500", self.source)
        self.assertIn("#16a34a", self.source)
        self.assertNotIn("#10b981", self.source)
        self.assertNotIn("bg-orange-100", self.source)
        self.assertNotIn("text-orange-800", self.source)

    def test_legacy_tokens_removed_from_browser_and_detail_templates(self):
        for rel in (
            "image_browser.html",
            "includes/gallery_results.html",
            "includes/_gallery_pager.html",
            "detail.html",
        ):
            text = (TEMPLATES / rel).read_text(encoding="utf-8")
            for legacy in ("bg-primary2", "text-text/", "border-text/", "ring-text/", "scrollbar-thin"):
                with self.subTest(template=rel, legacy=legacy):
                    self.assertNotIn(legacy, text)
