"""Consistency tests for PR-C2: Annotate page & Image Browser filters, controls, pills, and formatting."""
import html as html_lib
import re
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from django.conf import settings
from django.core.cache import cache
from django.test import SimpleTestCase
from django.urls import reverse

from beetlesgallery.beetles_app.testing import PageBehaviourCase, make_beetle, make_image, make_taxon
from beetlesgallery.beetles_app.views import GALLERY_SORTS

TEMPLATES = Path(settings.BASE_DIR) / "beetlesgallery" / "templates" / "beetles"


def opening_tag(html, marker):
    start = html.rfind("<", 0, html.index(marker))
    return html[start:html.index(">", start) + 1]


def strip_css_comments(text):
    return re.sub(r"/\*.*?\*/", "", text, flags=re.DOTALL)


class AnnotateConsistencyTests(SimpleTestCase):
    """Annotate inherits site-wide spinners, uses consistent wording/buttons/formatting, and shows active filter counts."""

    def setUp(self):
        self.source = (TEMPLATES / "tool_annotate.html").read_text(encoding="utf-8")
        style_start = self.source.index("<style>")
        style_end = self.source.index("</style>", style_start)
        self.style_no_comments = strip_css_comments(self.source[style_start:style_end])

    def test_no_conflicting_inline_loading_spinner_override(self):
        self.assertNotIn(".loading-spinner {", self.style_no_comments)
        self.assertNotIn(".loading-spinner-md", self.style_no_comments)
        self.assertNotIn(".loading-spinner-sm", self.style_no_comments)
        self.assertNotIn(".loading-spinner-xs", self.style_no_comments)
        self.assertNotIn("@keyframes annot-spin", self.style_no_comments)
        self.assertNotIn("annot-spin-calm", self.style_no_comments)
        self.assertIn(
            ".loading-spinner-light { border-color: rgba(255, 255, 255, 0.35); border-top-color: #ffffff; }",
            self.style_no_comments,
        )

    def test_validation_badges_say_not_validated_in_sentence_case(self):
        self.assertNotIn(">Unvalidated</span>", self.source)
        render_fn = self.source[self.source.index("function renderRoiAccordions()"):self.source.index("function labelHistoryHtml")]
        self.assertIn(">Not validated</span>", render_fn)
        self.assertNotIn("uppercase ml-2\">Validated", render_fn)
        self.assertNotIn("uppercase ml-2\">Not validated", render_fn)

        update_fn = self.source[self.source.index("function updateRoiAccordionInPlace(idx)"):self.source.index("async function saveRoiMetadata")]
        self.assertIn(">Not validated</span>", update_fn)
        self.assertNotIn("uppercase ml-2\">Validated", update_fn)
        self.assertNotIn("uppercase ml-2\">Not validated", update_fn)

    def test_apply_filters_buttons_have_no_stray_empty_icon(self):
        self.assertNotIn('<i class="text-xs"></i>', self.source)
        self.assertGreaterEqual(self.source.count("Apply filters"), 2)

    def test_select_controls_use_select_chevron_and_en_dash_sort_label(self):
        sort_tag = opening_tag(self.source, 'id="image-sort"')
        game_tag = opening_tag(self.source, 'id="game-filter"')
        self.assertIn("select-chevron", sort_tag)
        self.assertIn("select-chevron", game_tag)
        self.assertIn('<option value="name">File name A\u2013Z</option>', self.source)
        self.assertNotIn("File name A to Z", self.source)

    def test_checkbox_accent_uses_gray_600(self):
        checkbox = opening_tag(self.source, 'id="image_has_multiple_individuals"')
        self.assertIn("accent-gray-600", checkbox)
        self.assertNotIn("accent-gray-500", checkbox)

    def test_active_filter_dropdown_buttons_and_batch_labels_match_browser(self):
        btn_tag = opening_tag(self.source, 'onclick="toggleFilterDropdown(this)"')
        self.assertIn("border-gray-400 ring-1 ring-gray-200 text-gray-900 font-medium", btn_tag)
        update_fn = self.source[self.source.index("function updateButtonLabel(container)"):self.source.index("function updateActiveFilterSummary()")]
        self.assertIn("'border-gray-400', 'ring-1', 'ring-gray-200', 'text-gray-900', 'font-medium'", update_fn)
        self.assertNotIn("'bg-gray-100'", update_fn)

        self.assertIn(">Select visible</button>", self.source)
        self.assertIn(">Clear all</button>", self.source)
        self.assertNotIn(">Select All</button>", self.source)

    def test_taxonomy_preview_italicizes_genus_and_species(self):
        render_fn = self.source[self.source.index("function renderRoiAccordions()"):self.source.index("function labelHistoryHtml")]
        preview_idx = render_fn.index('id="tax-preview-${i}"')
        preview_block = render_fn[preview_idx:render_fn.index("</div>", preview_idx)]
        self.assertIn('class="italic"', preview_block)

        select_fn = self.source[self.source.index("function selectTaxonomy(idx, id, displayStr)"):self.source.index("// Close dropdowns on outside click")]
        self.assertIn("sp.className = 'italic'", select_fn)

    def test_read_only_file_dimensions_and_size_use_digit_groups(self):
        pop_fn = self.source[self.source.index("function populateImageForm()"):self.source.index("function cancelImageChanges()")]
        self.assertIn("digitGroupsText(state.currentImageDetails.image_width)", pop_fn)
        self.assertIn("digitGroupsText(state.currentImageDetails.image_height)", pop_fn)
        self.assertIn("digitGroupsText(state.currentImageDetails.image_size_bytes)", pop_fn)

    def test_revert_and_unvalidate_buttons_use_btn_secondary(self):
        img_unval = opening_tag(self.source, 'id="unvalidate-image-btn"')
        self.assertIn("btn-secondary", img_unval)
        self.assertIn('onclick="unvalidateWholeImage()"', img_unval)

        revert_btn = opening_tag(self.source, 'data-testid="revert-game-label"')
        self.assertIn("btn-secondary", revert_btn)
        self.assertIn("onclick=\"revertGameLabel(${i})\"", revert_btn)

        roi_unval = opening_tag(self.source, 'onclick="unvalidateRoi(${i})"')
        self.assertIn("btn-secondary", roi_unval)
        self.assertIn('id="btn-val-roi-${i}"', roi_unval)

        update_fn = self.source[self.source.index("function updateRoiAccordionInPlace(idx)"):self.source.index("async function saveRoiMetadata")]
        self.assertIn("valBtn.className = 'btn-secondary w-full mt-1';", update_fn)

    def test_label_history_loading_uses_unified_spinner(self):
        fn = self.source[self.source.index("async function toggleLabelHistory(el)"):self.source.index("function updateAccordionSelection()")]
        self.assertNotIn("animate-pulse", fn)
        self.assertIn("loading-spinner loading-spinner-xs", fn)
        self.assertIn("Loading</li>", fn)

    def test_active_filter_count_and_clear_filters_controls_exist(self):
        summary_start = self.source.index('<details id="advanced-filters-details"')
        summary_end = self.source.index("</summary>", summary_start)
        summary = self.source[summary_start:summary_end]
        self.assertIn("Advanced filters", summary)
        self.assertIn('id="annotate-filter-count"', summary)

        self.assertIn('id="annotate-active-filters-bar"', self.source)
        self.assertIn('id="btn-clear-annotate-filters"', self.source)
        self.assertIn('onclick="clearAllAnnotateFilters()"', self.source)
        self.assertIn("Clear filters", self.source)
        self.assertIn("function updateActiveFilterSummary()", self.source)
        self.assertIn("function clearAllAnnotateFilters()", self.source)


class ImageBrowserConsistencyTests(PageBehaviourCase):
    """Image Browser active filter pills, sort labels, select styling, and batch action labels."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        taxon = make_taxon(
            valid_species_id="T-AFF",
            scientific_name="Xyleborus affinis",
            subfamily="Scolytinae",
            tribe="Xyleborini",
            genus="Xyleborus",
            species="affinis",
        )
        img = make_image(
            image_institution="USDA",
            image_size_bytes=5 * 1024 * 1024,
            resolution_in_ppmm=12,
        )
        cls.beetle = make_beetle(
            image=img,
            taxon=taxon,
            bbox="validated",
            specimen_type_status="Holotype",
            collection_country="USA",
        )

    def get(self, query=""):
        cache.clear()
        return self.client.get(f"{reverse('beetles_image_browser')}?{query}")

    def test_active_filter_pills_use_human_labels_and_preserve_value_casing(self):
        query = (
            "type_status=Holotype&has_rois=Yes&all_rois_val=Yes"
            "&from_ai=No&label_source=None&species=affinis&institution=USDA"
        )
        response = self.get(query)
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()

        pills_start = html.index('data-testid="active-filter-pills"')
        pills_html = html[pills_start:html.index("</div>", pills_start)]

        for expected in (
            "Type Status: Holotype",
            "Has Bounding Boxes: Yes",
            "Has all ROIs validated: Yes",
            "Added via AI identification: No",
            "Name Source: None",
            "Species: affinis",
            "Institution: USDA",
        ):
            self.assertIn(expected, pills_html)

        for mangled in ("Type_Status", "Has_Rois", "All_Rois_Val", "From_Ai", "Label_Source"):
            self.assertNotIn(mangled, pills_html)

        # No CSS capitalize class mangling species epithets or acronyms
        self.assertNotIn("capitalize", pills_html)

    def test_text_size_and_resolution_pills_are_removable_links(self):
        query = "q=Xyleborus&country=USA&size_min=1&size_max=10&res_min=5&res_max=20&page=2"
        response = self.get(query)
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()

        pills_start = html.index('data-testid="active-filter-pills"')
        pills_html = html[pills_start:html.index("</div>", pills_start)]

        # Text pill is a removable <a> removing q and page while keeping other filters
        text_match = re.search(r'<a href="([^"]+)"[^>]*>\s*Text: Xyleborus\s*<span[^>]*>&times;</span>\s*</a>', pills_html)
        self.assertIsNotNone(text_match, pills_html)
        text_qs = parse_qs(urlparse(html_lib.unescape(text_match.group(1))).query)
        self.assertNotIn("q", text_qs)
        self.assertNotIn("page", text_qs)
        self.assertEqual(text_qs["country"], ["USA"])
        self.assertEqual(text_qs["size_min"], ["1"])

        # Size pill removes both size_min and size_max (and page), preserving q and res range
        size_match = re.search(r'<a href="([^"]+)"[^>]*>\s*Size: 1&ndash;10 MB\s*<span[^>]*>&times;</span>\s*</a>', pills_html)
        self.assertIsNotNone(size_match, pills_html)
        size_qs = parse_qs(urlparse(html_lib.unescape(size_match.group(1))).query)
        self.assertNotIn("size_min", size_qs)
        self.assertNotIn("size_max", size_qs)
        self.assertNotIn("page", size_qs)
        self.assertEqual(size_qs["q"], ["Xyleborus"])
        self.assertEqual(size_qs["res_min"], ["5"])
        self.assertEqual(size_qs["res_max"], ["20"])

        # Resolution pill uses full "Resolution" label and removes both res_min and res_max
        res_match = re.search(r'<a href="([^"]+)"[^>]*>\s*Resolution: 5&ndash;20 px/mm\s*<span[^>]*>&times;</span>\s*</a>', pills_html)
        self.assertIsNotNone(res_match, pills_html)
        res_qs = parse_qs(urlparse(html_lib.unescape(res_match.group(1))).query)
        self.assertNotIn("res_min", res_qs)
        self.assertNotIn("res_max", res_qs)
        self.assertNotIn("page", res_qs)
        self.assertEqual(res_qs["q"], ["Xyleborus"])
        self.assertEqual(res_qs["size_min"], ["1"])
        self.assertEqual(res_qs["size_max"], ["10"])
        self.assertNotIn("Res:", pills_html)

    def test_removing_sole_range_filter_links_cleanly_to_browser_url(self):
        response = self.get("size_min=1&size_max=10")
        html = response.content.decode()
        pills_start = html.index('data-testid="active-filter-pills"')
        pills_html = html[pills_start:html.index("</div>", pills_start)]
        size_match = re.search(r'<a href="([^"]+)"[^>]*>\s*Size: 1&ndash;10 MB', pills_html)
        self.assertIsNotNone(size_match)
        self.assertEqual(size_match.group(1), reverse("beetles_image_browser"))

    def test_select_chevron_en_dash_sort_labels_and_select_visible_button(self):
        self.assertEqual(GALLERY_SORTS["species"][0], "Species A\u2013Z")
        self.assertEqual(GALLERY_SORTS["species_desc"][0], "Species Z\u2013A")

        html = self.get().content.decode()
        per_page_tag = opening_tag(html, 'id="per-page-select"')
        sort_tag = opening_tag(html, 'id="sort-select"')
        self.assertIn("select-chevron", per_page_tag)
        self.assertIn("select-chevron", sort_tag)
        self.assertIn('for="per-page-select"', html)
        self.assertIn('for="sort-select"', html)

        self.assertIn(">Species A\u2013Z</option>", html)
        self.assertIn(">Species Z\u2013A</option>", html)
        self.assertNotIn("Species A to Z", html)
        self.assertNotIn("Species Z to A", html)

        self.assertIn("Select visible", html)
        self.assertIn("Clear all", html)
        self.assertNotIn("Select All", html)
