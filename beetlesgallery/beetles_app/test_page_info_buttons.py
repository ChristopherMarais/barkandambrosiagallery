"""Tests for unified icon-only Info ("How it works") buttons, shared <dialog> help modals,
and clean Multi-validate header (PR #748).
"""
from html.parser import HTMLParser
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.template import engines
from django.test import SimpleTestCase
from django.urls import reverse

from beetlesgallery.beetles_app import areas
from beetlesgallery.beetles_app.models import AreaGrant
from beetlesgallery.beetles_app.testing import PageBehaviourCase

ROOT = Path(settings.BASE_DIR) / "beetlesgallery"
TEMPLATES = ROOT / "templates"
CSS = ROOT / "static" / "css"


def render_include(name, context):
    return engines["django"].from_string("{% include '" + name + "' %}").render(context)


class _ElementExtractor(HTMLParser):
    """Collects matching elements by data-testid along with their inner text and child tags."""

    def __init__(self, target_testid):
        super().__init__()
        self.target_testid = target_testid
        self.found = []
        self._depth = 0
        self._current = None

    def handle_starttag(self, tag, attrs):
        attr_map = dict(attrs)
        if self._current is None and attr_map.get("data-testid") == self.target_testid:
            self._current = {"tag": tag, "attrs": attr_map, "text": [], "children": []}
            self._depth = 1
        elif self._current is not None:
            self._depth += 1
            self._current["children"].append((tag, attr_map))

    def handle_data(self, data):
        if self._current is not None:
            self._current["text"].append(data)

    def handle_endtag(self, tag):
        if self._current is not None:
            self._depth -= 1
            if self._depth == 0:
                self._current["visible_text"] = "".join(self._current["text"]).strip()
                self.found.append(self._current)
                self._current = None


def extract_by_testid(html, testid):
    parser = _ElementExtractor(testid)
    parser.feed(html)
    return parser.found


class SharedInfoButtonIncludeTests(SimpleTestCase):
    """Shared info_button.html renders a clean icon-only button or link with accessible labels."""

    def test_dialog_button_renders_icon_only_with_accessibility_and_hit_area(self):
        html = render_include(
            "beetles/includes/info_button.html",
            {
                "dialog_id": "sample-info-dialog",
                "btn_id": "sample-info-btn",
                "testid": "sample-info-btn",
                "label": "How this page works",
            },
        )
        elems = extract_by_testid(html, "sample-info-btn")
        self.assertEqual(len(elems), 1)
        btn = elems[0]
        self.assertEqual(btn["tag"], "button")
        self.assertEqual(btn["attrs"].get("type"), "button")
        self.assertEqual(btn["attrs"].get("id"), "sample-info-btn")
        self.assertEqual(btn["attrs"].get("data-info-dialog-open"), "sample-info-dialog")
        self.assertEqual(btn["attrs"].get("aria-haspopup"), "dialog")
        self.assertEqual(btn["attrs"].get("aria-controls"), "sample-info-dialog")
        self.assertEqual(btn["attrs"].get("aria-label"), "How this page works")
        self.assertEqual(btn["attrs"].get("title"), "How this page works")
        self.assertEqual(btn["visible_text"], "")
        classes = set(btn["attrs"].get("class", "").split())
        for expected in ("btn-info-icon", "hit-area"):
            self.assertIn(expected, classes)
        self.assertNotIn("btn-secondary", classes)
        self.assertEqual(len(btn["children"]), 1)
        icon_tag, icon_attrs = btn["children"][0]
        self.assertEqual(icon_tag, "i")
        self.assertIn("fi-rr-info", icon_attrs.get("class", ""))
        self.assertEqual(icon_attrs.get("aria-hidden"), "true")

    def test_href_variant_renders_icon_only_link_with_default_label(self):
        html = render_include(
            "beetles/includes/info_button.html",
            {"href": "/game/how-it-works/", "testid": "game-info-link"},
        )
        elems = extract_by_testid(html, "game-info-link")
        self.assertEqual(len(elems), 1)
        link = elems[0]
        self.assertEqual(link["tag"], "a")
        self.assertEqual(link["attrs"].get("href"), "/game/how-it-works/")
        self.assertEqual(link["attrs"].get("aria-label"), "How it works")
        self.assertEqual(link["attrs"].get("title"), "How it works")
        self.assertEqual(link["visible_text"], "")
        self.assertIn("hit-area", link["attrs"].get("class", ""))
        self.assertIn("fi-rr-info", link["children"][0][1].get("class", ""))


class GlobalDialogHandlerAndStylesTests(SimpleTestCase):
    """base.html provides delegated open/close/backdrop handling and input.css/style.css define styles."""

    def test_base_template_has_delegated_info_dialog_script(self):
        base = (TEMPLATES / "base.html").read_text(encoding="utf-8")
        self.assertIn('"[data-info-dialog-open]"', base)
        self.assertIn('"[data-info-dialog-close]"', base)
        self.assertIn("dlg.showModal()", base)
        self.assertIn("parentDlg.close()", base)
        self.assertIn('e.target.classList.contains("page-info-dialog")', base)

    def test_css_defines_info_button_and_page_info_dialog_styles(self):
        src = (CSS / "input.css").read_text(encoding="utf-8")
        built = (CSS / "style.css").read_text(encoding="utf-8")
        for selector in (
            ".page-title-row",
            ".btn-info-icon",
            ".btn-info-icon > i",
            ".page-info-dialog",
            ".page-info-head",
            ".page-info-title",
            ".page-info-close",
            ".page-info-body",
            ".page-info-list",
            ".page-info-foot",
        ):
            with self.subTest(selector=selector):
                self.assertIn(selector, src)
                self.assertIn(selector, built)

    def test_top_right_page_info_buttons_share_uniform_larger_size_while_in_page_buttons_stay_small(self):
        src = (CSS / "input.css").read_text(encoding="utf-8")
        built = (CSS / "style.css").read_text(encoding="utf-8")

        for stylesheet in (src, built):
            start = stylesheet.index(".btn-info-icon {")
            end = stylesheet.index(".btn-info-icon i {", start)
            rule = stylesheet[start:end]
            self.assertIn("width: 2.75rem;", rule)
            self.assertIn("height: 2.75rem;", rule)

            override_start = stylesheet.index(".btn-info-icon > i {")
            override_rule = stylesheet[override_start:stylesheet.index("}", override_start)]
            self.assertIn("font-size: 1.25rem;", override_rule)

        info_inc = (TEMPLATES / "beetles" / "includes" / "info_button.html").read_text(encoding="utf-8")
        self.assertIn("fi fi-rr-info text-xl", info_inc)
        self.assertNotIn("text-base", info_inc)

        game_play = (TEMPLATES / "beetles" / "game_play.html").read_text(encoding="utf-8")
        self.assertIn('id="open-help" class="icon-btn"', game_play)
        self.assertIn('data-testid="open-help"><i class="fi fi-rr-info text-xl" aria-hidden="true"></i></button>', game_play)
        self.assertIn("#open-help { width: 2.75rem; height: 2.75rem;", game_play)

        # In-page info buttons (inside cards/sections) remain compact and do not use page-level .btn-info-icon
        losses_inc = (TEMPLATES / "beetles" / "includes" / "game_losses.html").read_text(encoding="utf-8")
        self.assertIn("w-7 h-7", losses_inc)
        self.assertIn("fi fi-rr-info text-sm", losses_inc)
        self.assertNotIn("btn-info-icon", losses_inc)

        taxon_facts = (TEMPLATES / "beetles" / "includes" / "taxon_facts.html").read_text(encoding="utf-8")
        self.assertIn("kg-section-info-btn", taxon_facts)
        self.assertNotIn("btn-info-icon", taxon_facts)


class ComplexPagesInfoButtonsTests(PageBehaviourCase):
    """Multi-validate, Image browser, Annotate, and IBBI-AI each render an icon-only Info button and dialog."""

    def setUp(self):
        super().setUp()
        self.checker = get_user_model().objects.create_user("info_checker", password="pw")
        AreaGrant.objects.create(user=self.checker, area=areas.BULK_VALIDATE)
        AreaGrant.objects.create(user=self.checker, area=areas.BOXES)

    def _assert_icon_button_and_dialog(self, html, btn_testid, dialog_id, expected_terms):
        buttons = extract_by_testid(html, btn_testid)
        self.assertEqual(len(buttons), 1, f"Expected 1 {btn_testid} button")
        btn = buttons[0]
        self.assertEqual(btn["tag"], "button")
        self.assertEqual(btn["visible_text"], "", f"{btn_testid} must be icon-only")
        self.assertEqual(btn["attrs"].get("data-info-dialog-open"), dialog_id)
        self.assertIn("hit-area", btn["attrs"].get("class", ""))
        self.assertIn("btn-info-icon", btn["attrs"].get("class", ""))
        self.assertIn("fi-rr-info", btn["children"][0][1].get("class", ""))

        dialogs = extract_by_testid(html, dialog_id)
        self.assertEqual(len(dialogs), 1, f"Expected 1 {dialog_id} dialog")
        dlg = dialogs[0]
        self.assertEqual(dlg["tag"], "dialog")
        self.assertEqual(dlg["attrs"].get("id"), dialog_id)
        self.assertIn("page-info-dialog", dlg["attrs"].get("class", ""))
        dlg_text = dlg["visible_text"]
        for term in expected_terms:
            self.assertIn(term, dlg_text)

    def test_bulk_validate_clean_header_info_modal_and_record_id_label(self):
        self.client.force_login(self.checker)
        html = self.client.get(reverse("bulk_validate")).content.decode("utf-8")

        self._assert_icon_button_and_dialog(
            html,
            btn_testid="bulk-info-btn",
            dialog_id="bulk-info-dialog",
            expected_terms=(
                "How Multi-validate works",
                "What appears here",
                "Inspecting & selecting",
                "Annotate locks",
                "Filters & sorting",
                "cannot be bulk-validated until closed",
            ),
        )

        # Verbose intro paragraph removed from directly under <h1> (moved inside #bulk-info-dialog)
        h1_end = html.index("</h1>", html.index('<h1 class="page-title">Multi-validate</h1>'))
        dlg_start = html.index('<dialog id="bulk-info-dialog"')
        self.assertNotIn("Unvalidated images with bounding boxes.", html[h1_end:dlg_start])
        self.assertNotIn('class="text-gray-600 mb-6 max-w-3xl"', html)

        # Legacy popup modal removed completely; Details links straight to Specimen Detail
        self.assertNotIn("bulk-roi-detail-modal", html)
        self.assertNotIn("addCopyIdRow(provDl, 'ROI ID', roi.id)", html)

        # Lock badge uses unified UIcon (fi-rr-lock), not an inline SVG padlock
        bulk_src = (TEMPLATES / "beetles" / "bulk_validate.html").read_text(encoding="utf-8")
        bulk_results_src = (TEMPLATES / "beetles" / "includes" / "bulk_validate_results.html").read_text(encoding="utf-8")
        self.assertIn("fi-rr-lock", bulk_results_src)
        self.assertNotIn("<svg", bulk_src)
        self.assertNotIn("<svg", bulk_results_src)

    def test_image_browser_renders_info_button_and_dialog(self):
        html = self.client.get(reverse("beetles_image_browser")).content.decode("utf-8")
        self._assert_icon_button_and_dialog(
            html,
            btn_testid="browser-info-btn",
            dialog_id="browser-info-dialog",
            expected_terms=(
                "How the image browser works",
                "Search & filters",
                "Cards vs. gallery",
                "Selecting & downloading",
                "Record IDs",
            ),
        )

    def test_annotate_renders_info_button_dialog_and_guards_shortcuts(self):
        self.client.force_login(self.checker)
        html = self.client.get(reverse("tool_annotate")).content.decode("utf-8")
        self._assert_icon_button_and_dialog(
            html,
            btn_testid="annotate-info-btn",
            dialog_id="annotate-info-dialog",
            expected_terms=(
                "How image annotation works",
                "Boxes & ROIs",
                "Naming & validating",
                "Image locks",
                "AI suggestions",
                "Keyboard shortcuts",
            ),
        )
        self.assertIn("document.querySelector('dialog[open]')", html)

    def test_classify_renders_info_button_and_dialog(self):
        html = self.client.get(reverse("tool_classify")).content.decode("utf-8")
        self._assert_icon_button_and_dialog(
            html,
            btn_testid="classify-info-btn",
            dialog_id="classify-info-dialog",
            expected_terms=(
                "How IBBI-AI works",
                "Upload or gallery photo",
                "Model options",
                "Box colours & confidence vibrancy",
                "Keeping photos for curation",
            ),
        )
